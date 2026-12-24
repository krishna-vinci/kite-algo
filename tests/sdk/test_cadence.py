"""Isolated cadence checks with no calendar, network or execution service."""
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.strategies import cadence as preview
from kite_algo_worker import cadence as cadence_module
from kite_algo_worker.cadence import Cadence, Lookback, Trigger
from kite_algo_worker.exceptions import CalendarRangeUncoveredError, KiteAlgoWorkerError


DAY = date(2026, 12, 17)
OPEN = datetime(2026, 12, 17, 3, 45, tzinfo=timezone.utc)


def calendar_rows(first, last, **source):
    day, end = date.fromisoformat(first), date.fromisoformat(last)
    rows = []
    while day <= end:
        rows.append(dict(session_date=day.isoformat(), verified=True, opens_at="09:15", closes_at="15:30",
                         session_type="HOLIDAY" if day.weekday() >= 5 else "REGULAR"))
        day += timedelta(days=1)
    return dict(source, sessions=rows)


@pytest.fixture
def ctx(monkeypatch):
    monkeypatch.setattr(preview.market_session, "verified_session_window", lambda *_: (time(9, 15), time(15, 30)))
    client = SimpleNamespace(
        preview_cadence=lambda spec, day: preview.preview_cadence(spec, date.fromisoformat(day)),
        get_market_calendar=Mock(side_effect=calendar_rows),
        get_historical_candles=Mock(return_value={
            "symbol": "NSE:TEST", "interval": "minute", "timeframe": "minute",
            "source": "historical_db", "candles": [],
        }),
        calculate_indicator=Mock(return_value={
            "ready": True, "values": [None] * 49 + [19.5], "name": "sma",
            "timestamps": [(OPEN + timedelta(minutes=i)).isoformat() for i in range(50)],
        }),
    )
    return SimpleNamespace(client=client, session=None, candles=Mock(), occurrence={"evaluation_id": "sched:1:2026-12-17"})


def bind(ctx, kind, **kwargs):
    return Cadence(ctx, Trigger(1, kind, "NSE", **kwargs), day=DAY.isoformat())


@pytest.mark.parametrize(("kind", "expected"), [
    ("daily", "daily:2026-12-17"), ("weekly", "weekly:2026-W51"), ("monthly", "monthly:2026-12"),
])
def test_finite_calendar_callback_is_read_only_and_keeps_intended_period(ctx, kind, expected):
    cadence = bind(ctx, kind, missed="latest")

    def callback(inputs):
        with pytest.raises(TypeError):
            inputs["snapshot"]["input"]["foo"] = "changed"
        assert inputs["evaluation_id"] == ctx.occurrence["evaluation_id"]
        return inputs["trigger_key"]

    now = OPEN + timedelta(minutes=12)
    assert cadence.dispatch(callback, now=now) == expected
    assert cadence.dispatch(callback, now=now)["status"] == "duplicate"
    assert cadence.dispatch(callback, now=OPEN + timedelta(hours=8))["status"] == "skipped"


def test_preview_shift_special_hours_unknown_calendar(monkeypatch):
    intended = date(2026, 12, 31)
    spec = {"kind": "monthly", "schema_version": 1, "exchange": "NSE", "holiday": "next"}
    monkeypatch.setattr(preview.market_session, "verified_session_window",
                        lambda exchange, day: None if day == intended else (time(12), time(13)))
    shifted = preview.preview_cadence(spec, intended)
    assert shifted["period_key"] == "monthly:2026-12"
    assert shifted["session_date"] == "2027-01-01"
    assert shifted["first_at"] == "2027-01-01T06:30:00+00:00"
    monkeypatch.setattr(preview.market_session, "verified_session_window", Mock(side_effect=RuntimeError))
    assert preview.preview_cadence(spec, intended)["status"] == "calendar_unavailable"
    with pytest.raises(ValueError):
        preview.preview_cadence({**spec, "schema_version": 2}, intended)


def test_absolute_slots_skip_old_inputs_and_require_exact_closed_bar(ctx):
    interval = bind(ctx, "minutes", every=5, instruments=[9], source="closed_bar")
    boundary = OPEN + timedelta(minutes=25)
    bar = {"instrument_token": 9, "closed_at": boundary.isoformat(), "is_complete": True}
    assert interval.dispatch(lambda d: d["trigger_key"], data=bar, now=boundary) == "minutes:2026-12-17:5"
    assert interval.dispatch(None, data=bar, now=boundary + timedelta(minutes=5))["status"] == "skipped"
    seconds = bind(ctx, "seconds", every=30, source="latest_quote", instruments=[9])
    assert seconds.dispatch(None, now=boundary, data={"instrument_token": 9, "received_at": OPEN})["status"] == "skipped"
    assert bind(ctx, "session", every=60)._occurrence({}, boundary)[0] == "session:2026-12-17:25"


def test_tick_identity_and_sample_report_only_pre_boundary_observations(ctx):
    ticks = bind(ctx, "received_tick", instruments=[9])
    sampled = bind(ctx, "sampled_tick", every=2, instruments=[9])
    for seq in (1, 2, 3):
        now = OPEN + timedelta(seconds=seq - 1)
        item = {"instrument_token": 9, "sequence": seq, "received_at": now.isoformat(),
                "feed_epoch": "123", "shard_id": 1, "cursors": {"1": ["123", seq]}}
        assert ticks._occurrence(item, now)[0] == f"tick:123:1:{seq}:9"
        candidate = sampled._occurrence(item, now)
        if seq < 3:
            assert candidate is None
    key, data, watermark = candidate
    assert key == "sampled:2026-12-17:1:9"
    assert (data["sequence"], data["skipped"], data["age_ms"]) == (2, 1, 1000)
    assert watermark["cursors"]["1"] == ["123", 3]


def test_indicator_requires_distinct_completed_history_and_no_missed_crossing(ctx):
    candles = [{"ts": (OPEN + timedelta(minutes=i)).isoformat(), "close": i + 1, "is_complete": True}
               for i in range(50)]
    series = {"symbol": "NSE:TEST", "interval": "minute", "candles": candles[:49] + [candles[0]],
              "current": {**candles[49], "is_complete": False}}
    ctx.candles.return_value = series
    need = Lookback("NSE:TEST", "minute", 50, indicator={"name": "sma", "period": 50})
    trigger = Trigger(1, "event", "NSE", event_kind="indicator")
    cadence = Cadence(ctx, trigger, day=DAY.isoformat(), lookbacks=[need])
    now = OPEN + timedelta(minutes=50)
    event = {"producer": "bars", "event_id": "cross-1", "kind": "indicator", "occurred_at": now.isoformat()}
    warming = cadence.dispatch(None, data=event, now=now)
    assert warming["status"] == "warming" and warming["series"][0]["available"] == 49
    ctx.client.calculate_indicator.assert_not_called()
    series["candles"].append(candles[49])
    assert cadence.readiness(now=now)
    assert len(ctx.client.calculate_indicator.call_args.args[0]["bars"]) == 50
    assert cadence.dispatch(None, data=event, now=now)["status"] == "duplicate"
    ctx.client.calculate_indicator.return_value = {"ready": True, "values": [None]}
    assert not cadence.readiness(now=now)
    series["candles"][0] = {**candles[0], "ts": "invalid"}
    assert not cadence.readiness(now=now)
    assert cadence.progress[0]["reason"] == "invalid_candle"


def test_sparse_cache_repairs_expected_slots_across_verified_session_break(ctx):
    previous = OPEN - timedelta(days=1) + timedelta(minutes=374)
    def candle(stamp):
        return dict(ts=stamp.isoformat(), close=123, is_complete=True)

    ctx.candles.return_value = dict(symbol="NSE:TEST", interval="minute",
                                    candles=[candle(previous - timedelta(minutes=1)), candle(OPEN)])
    now = OPEN + timedelta(minutes=1, seconds=20)
    cadence = Cadence(ctx, Trigger(1, "event", "NSE", event_kind="price"),
                      day=DAY.isoformat(), lookbacks=[Lookback("NSE:TEST", "minute", 2)])
    assert not cadence.readiness(now=now)
    assert cadence.progress[0]["missing"] == [previous.isoformat()]
    assert not cadence.readiness(now=now)
    ctx.client.get_historical_candles.assert_called_once_with(
        "NSE:TEST", timeframe="minute", from_date=previous,
        to_date=previous + timedelta(seconds=1), ingest=False, passthrough=False)
    ctx.client.get_historical_candles.return_value["candles"] = [candle(previous)]
    assert cadence.lookbacks[0].read(ctx, now)["ready"]
    ctx.client.get_historical_candles.return_value["candles"] = []
    assert not cadence.lookbacks[0].read(ctx, now + timedelta(minutes=1))["ready"]


def test_daily_uses_final_cached_sessions_and_blocks_unverified_dates(ctx):
    days = [DAY - timedelta(days=d) for d in (2, 1)]
    history = dict(symbol="NSE:TEST", timeframe="day", interval="day", source="historical_db",
                   complete=False, candles=[dict(ts=f"{d}T00:00:00+05:30", close=42, is_complete=True) for d in days])
    ctx.client.get_historical_candles.return_value = history
    need = Lookback("NSE:TEST", "day", 2)
    assert need.read(ctx, OPEN)["reason"] == "daily_not_final"
    history["complete"] = True
    assert need.read(ctx, OPEN)["ready"]
    assert ctx.client.get_historical_candles.call_args.kwargs["to_date"].date() == days[-1]
    forming = Lookback("NSE:TEST", "day", 1, completed_only=False)
    assert forming.read(ctx, OPEN)["reason"] == "forming_day_not_cached"
    ctx.candles.assert_not_called()
    ctx.client.get_market_calendar.side_effect = lambda *args, **kwargs: dict(kwargs, sessions=[])
    assert need.read(ctx, OPEN)["reason"] == "calendar_unavailable"


def test_short_last_bar_requires_verified_early_close_even_if_storage_marks_it_final(ctx):
    def special(first, last, **source):
        data = calendar_rows(first, last, **source)
        data["sessions"][-1].update(session_type="SPECIAL", closes_at="09:22")
        return data

    ctx.client.get_market_calendar.side_effect = special
    starts = [OPEN, OPEN + timedelta(minutes=5)]
    ctx.candles.return_value = dict(symbol="NSE:TEST", interval="5minute", candles=[
        dict(ts=stamp, close=100, is_complete=True) for stamp in starts])
    need = Lookback("NSE:TEST", "5minute", 1)
    assert need.read(ctx, OPEN + timedelta(minutes=6))["latest"] == starts[0].isoformat()
    assert need.read(ctx, OPEN + timedelta(minutes=7))["latest"] == starts[1].isoformat()
    ctx.client.get_historical_candles.assert_not_called()


def test_lookback_accepts_enough_recent_verified_days_without_skipping_an_uncovered_day(ctx):
    recent = DAY - timedelta(days=1)
    calls = []

    def calendar(first, last, **source):
        calls.append((first, last))
        if date.fromisoformat(first) < recent:
            raise CalendarRangeUncoveredError("uncovered fixture", status_code=503)
        return calendar_rows(first, last, **source)

    # Two completed days are available. The wider page asks for a date the
    # caller does not need after today's completed session is counted.
    ctx.client.get_market_calendar.side_effect = calendar
    need = Lookback("NSE:TEST", "day", 2)
    history = dict(symbol="NSE:TEST", timeframe="day", interval="day", source="historical_db",
                   complete=True, candles=[dict(ts=f"{d}T00:00:00+05:30", close=42, is_complete=True)
                                           for d in (recent, DAY)])
    ctx.client.get_historical_candles.return_value = history
    now = OPEN + timedelta(hours=7)
    assert need.read(ctx, now)["ready"]
    assert calls[-2:] == [((recent - timedelta(days=1)).isoformat(), recent.isoformat()),
                         (recent.isoformat(), recent.isoformat())]
    assert Lookback("NSE:TEST", "day", 3).read(ctx, now)["reason"] == "calendar_unavailable"


def test_session_uses_durable_claim_and_suppresses_execution_feedback(ctx):
    ctx.session = SimpleNamespace(market_open=lambda **kwargs: True)
    ctx.run_id = "run-test"
    ctx.run = SimpleNamespace(session_nonce="fixture")
    ctx.client.begin_decision = Mock(side_effect=lambda body, **kw: {
        **body, "status": "claimed", "state": {}, "revision": 0, "lease_epoch": 1,
        "decision_time": OPEN.isoformat(), "evaluation_id": "session:s:2026-12-17:9",
    })
    ctx.client.commit_decision = Mock(return_value={"status": "noop"})
    cadence = bind(ctx, "event", event_kind="fill")
    event = {"producer": "ledger", "event_id": "trade-1", "kind": "fill", "occurred_at": OPEN.isoformat()}
    with pytest.raises(ValueError, match="cannot propose"):
        cadence.dispatch(lambda _: {"next_state": {}, "proposal": {"target_kind": "order"}}, data=event, now=OPEN)
    ctx.client.commit_decision.assert_not_called()
    callback = Mock(return_value={"next_state": {"filled": 1}, "proposal": None})
    assert cadence.dispatch(callback, data=event, now=OPEN) == {"status": "noop"}
    assert cadence.dispatch(callback, data=event, now=OPEN)["status"] == "duplicate"
    callback.assert_called_once()
    commit = ctx.client.commit_decision.call_args.args[0]
    assert commit["evaluation_id"] == "session:s:2026-12-17:9" and commit["lease_epoch"] == 1
    assert commit["proposal"] is None and commit["next_state"] == {"filled": 1}


@pytest.mark.parametrize("kind", ["event", "received_tick"])
@pytest.mark.parametrize("delay", ["warmup", "claim", "callback"])
def test_stale_session_input_never_commits_proposal_or_callback_state(ctx, monkeypatch, kind, delay):
    clock_context(ctx)
    elapsed = [0.0]
    monkeypatch.setattr(cadence_module, "time", SimpleNamespace(monotonic=lambda: elapsed[0]))
    if kind == "event":
        cadence = bind(ctx, "event", event_kind="price", freshness_ms=100)
        payload = {"producer": "fixture", "event_id": "one", "kind": "price", "occurred_at": OPEN.isoformat()}
    else:
        cadence = bind(ctx, "received_tick", instruments=[9], freshness_ms=100)
        payload = {"instrument_token": 9, "received_at": OPEN.isoformat(), "exchange_timestamp": OPEN.isoformat(),
                   "feed_epoch": "123", "shard_id": 1, "sequence": 1, "cursors": {"1": ["123", 1]}}

    def warmup(**_):
        if delay == "warmup":
            elapsed[0] = 0.2
        return True

    def begin(request, **_):
        claim_delay = 200 if delay == "claim" else 80
        return {**request, "status": "claimed", "state": {"value": 1}, "revision": 0, "lease_epoch": 1,
                "decision_time": (OPEN + timedelta(milliseconds=claim_delay)).isoformat(),
                "evaluation_id": "session:s:2026-12-17:0"}

    def decide(_):
        elapsed[0] += 0.05
        return {"proposal": {"target_kind": "single_instrument", "payload": {}}, "next_state": {"value": 99}}

    monkeypatch.setattr(cadence, "readiness", warmup)
    ctx.client.begin_decision = Mock(side_effect=begin)
    callback = Mock(side_effect=decide)
    result = cadence.dispatch(callback, data=payload, now=OPEN)
    if delay == "warmup":
        assert result == {"status": "skipped", "reason": "stale_input"}
        ctx.client.begin_decision.assert_not_called()
        ctx.client.commit_decision.assert_not_called()
    else:
        assert result["status"] == "noop"
        commit = ctx.client.commit_decision.call_args.args[0]
        assert commit["proposal"] is None
        assert commit["next_state"] == {"value": 1}
    assert callback.call_count == int(delay == "callback")


def clock_context(ctx, *, seconds=12, slot=-1, day=DAY, opened=OPEN):
    ctx.session = SimpleNamespace(
        date=day.isoformat(), opens_at=opened.isoformat(), closes_at=(opened + timedelta(hours=6)).isoformat(),
        market_open=lambda **kwargs: True,
    )
    ctx.occurrence = {"due_at": opened.isoformat(), "stop_at": (opened + timedelta(seconds=seconds)).isoformat()}
    ctx.run_id, ctx.run = "run-test", SimpleNamespace(session_nonce="synthetic")
    ctx.progress = Mock(return_value={"recorded": True})
    ctx.client.decision_checkpoint = Mock(return_value={"watermark": {"slot": slot}})
    ctx.client.begin_decision = Mock(side_effect=lambda body, **kw: {
        **body, "status": "claimed", "state": {"nested": [1]}, "revision": 0, "lease_epoch": 1,
        "decision_time": opened.isoformat(), "evaluation_id": f"session:s:{day.isoformat()}:0",
    })
    ctx.client.commit_decision = Mock(return_value={"status": "noop"})
    stamps = [opened]

    def sleep(duration):
        stamps[0] += timedelta(seconds=duration)

    ctx.quotes = lambda tokens: {"missing": [], "quotes": [{
        "instrument_token": tokens[0], "last_price": 100, "received_at": stamps[0].isoformat(),
    }]}
    return dict(clock=lambda: stamps[0], sleep=sleep)


@pytest.mark.parametrize("scenario", ["no_reducer", "expired", "restored"])
def test_stream_rebuild_is_state_only_and_only_live_tick_reaches_decision(ctx, scenario):
    now = datetime.now(timezone.utc)
    clock_context(ctx, opened=now)
    cadence = bind(ctx, "received_tick", instruments=[9])
    cadence.preview.update(first_at=(now - timedelta(minutes=1)).isoformat(),
                           cutoff=(now + timedelta(minutes=1)).isoformat())
    ctx.client.decision_checkpoint.return_value = {"watermark": {"cursors": {"1": ["123", 4]}}}

    def ticks(*args, **kwargs):
        assert kwargs["cursors"] == {"1": ["123", 4]}
        tick = dict(instrument_token=9, shard_id=1, feed_epoch="123")
        yield {"reconstruction": dict(tick, sequence=5, cursors={"1": ["123", 5]}, replayed=True,
                                      received_at=(now - timedelta(seconds=20)).isoformat())}
        live_at = now - timedelta(seconds=10) if scenario == "expired" else now
        yield {"ticks": [dict(tick, sequence=6, cursors={"1": ["123", 6]}, received_at=live_at.isoformat())]}

    ctx.client.stream_ticks = ticks
    decision = Mock(return_value={"next_state": {"seen": 6}, "proposal": None})
    rebuild = Mock(side_effect=lambda state, tick: {"seen": tick["sequence"]})
    stream = cadence.stream(decision, rebuild=None if scenario == "no_reducer" else rebuild)
    if scenario == "no_reducer":
        with pytest.raises(RuntimeError, match="state rebuild callback"):
            next(stream)
        decision.assert_not_called()
        ctx.client.begin_decision.assert_not_called()
        return
    assert next(stream)["status"] == "noop"
    decision.assert_not_called()
    payload = ctx.client.commit_decision.call_args.args[0]
    assert payload["trigger_key"] == "rebuild:123:1:5:9"
    assert payload["proposal"] is None and payload["next_state"] == {"seen": 5}
    if scenario == "expired":
        with pytest.raises(RuntimeError, match="expired during reconstruction"):
            next(stream)
        decision.assert_not_called()
        return
    assert next(stream)["status"] == "noop"
    assert decision.call_args.args[0]["snapshot"]["input"]["sequence"] == 6
    assert decision.call_count == rebuild.call_count == 1
    stream.close()


@pytest.mark.parametrize("recorded", [True, False])
def test_stream_reports_progress_on_live_ticks_and_stops_if_it_is_not_recorded(ctx, monkeypatch, recorded):
    clock_context(ctx)
    cadence = bind(ctx, "received_tick", instruments=[9])
    elapsed = 0
    reports = []
    closed = False

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(OPEN.timestamp() + elapsed, tz)

    monkeypatch.setattr(cadence_module, "datetime", Clock)
    monkeypatch.setattr(cadence_module, "time", SimpleNamespace(monotonic=lambda: elapsed))

    def progress(note):
        reports.append((elapsed, note))
        return {"recorded": recorded}

    def ticks(*args, **kwargs):
        nonlocal closed, elapsed
        try:
            for seq, elapsed in enumerate((0, 1, 4, 5, 6), 1):
                yield {"ticks": [{
                    "instrument_token": 9, "received_at": Clock.now(timezone.utc).isoformat(),
                    "sequence": seq, "feed_epoch": "123", "shard_id": 1, "cursors": {"1": ["123", seq]},
                }]}
        finally:
            closed = True

    ctx.progress = progress
    ctx.client.stream_ticks = ticks
    callback = Mock(return_value={"next_state": {}, "proposal": None})
    stream = cadence.stream(callback)
    assert reports == []
    if recorded:
        assert [next(stream)["status"] for _ in range(5)] == ["noop"] * 5
        assert reports == [(0, "cadence stream"), (5, "cadence stream")]
        assert callback.call_count == 5
        stream.close()
    else:
        with pytest.raises(RuntimeError, match="hosted progress was not recorded"):
            next(stream)
        ctx.client.begin_decision.assert_not_called()
        callback.assert_not_called()
    assert closed


def test_clock_resumes_without_replaying_slots_and_reports_liveness(ctx):
    controls = clock_context(ctx, seconds=12, slot=0)
    cadence = bind(ctx, "seconds", source="latest_quote", every=2, instruments=[9])
    decisions = []

    def callback(inputs):
        decisions.append(inputs["watermark"]["slot"])
        if len(decisions) == 1:
            controls["sleep"](5)
        return {"next_state": {}, "proposal": None}

    results = list(cadence.run_clock(callback, **controls))
    assert decisions == [1, 3, 4, 5]
    assert [row["missed_slots"] for row in results] == [1, 1, 0, 0]
    expired = ctx.client.commit_decision.call_args_list[0].args[0]
    assert expired["proposal"] is None and expired["next_state"] == {"nested": [1]}
    assert ctx.progress.call_count >= 2
    assert controls["clock"]() == OPEN + timedelta(seconds=12)


def test_minute_clock_drops_slow_reader_and_stops_on_request(ctx):
    controls = clock_context(ctx, seconds=180)
    cadence = bind(ctx, "minutes", source="closed_bar", every=1, instruments=[9])
    stopped = [False]

    def read(boundary):
        if boundary == OPEN:
            controls["sleep"](62)
        else:
            stopped[0] = True
        return {"instrument_token": 9, "is_complete": True, "closed_at": boundary.isoformat()}

    results = list(cadence.run_clock(None, data_reader=read, stop=lambda: stopped[0], **controls))
    assert results == [{"status": "skipped", "missed_slots": 1}]
    ctx.client.begin_decision.assert_not_called()


def test_calendar_clock_evaluates_only_intended_session_and_fails_closed(ctx):
    controls = clock_context(ctx)
    cadence = bind(ctx, "weekly")
    assert not list(cadence.run_clock(None, **controls))  # Thursday, default Monday anchor
    callback = Mock(return_value={"next_state": {}, "proposal": None})
    assert list(cadence.run_clock(callback, intended_day=DAY.isoformat(), **controls)) == [
        {"status": "noop", "missed_slots": 0}
    ]
    callback.assert_called_once()
    ctx.client.decision_checkpoint.return_value = {"pending_trigger": "unresolved"}
    with pytest.raises(RuntimeError, match="pending"):
        list(bind(ctx, "daily").run_clock(None, **controls))
    ctx.client.decision_checkpoint.return_value = {}
    ctx.progress.return_value = {"recorded": False}
    with pytest.raises(RuntimeError, match="progress"):
        list(bind(ctx, "session").run_clock(None, **controls))


@pytest.mark.parametrize(("catch_up_seconds", "delay", "expected"), [
    (0, 15, {"status": "skipped", "missed_slots": 1}),
    (30, 15, {"status": "noop", "catch_up": True, "missed_slots": 0}),
    (30, 30, {"status": "skipped", "reason": "catch_up_window_expired", "missed_slots": 1}),
])
def test_investment_catch_up_requires_opt_in_and_expires(ctx, catch_up_seconds, delay, expected):
    controls = clock_context(ctx, seconds=90)
    cadence = bind(ctx, "weekly", catch_up_seconds=catch_up_seconds,
                   source="latest_quote", instruments=[9])
    controls["sleep"](delay)
    callback = Mock(return_value={"proposal": None, "next_state": {}})
    assert list(cadence.run_clock(callback, intended_day=DAY.isoformat(), **controls)) == [expected]
    if expected.get("catch_up"):
        callback.assert_called_once()
        assert callback.call_args.args[0]["trigger_key"] == "weekly:2026-W51"
        quote = callback.call_args.args[0]["snapshot"]["input"]
        assert quote["received_at"] == controls["clock"]().isoformat()
    else:
        callback.assert_not_called()
        ctx.client.begin_decision.assert_not_called()


def test_investment_catch_up_does_not_read_stale_quotes(ctx):
    controls = clock_context(ctx, seconds=90)
    cadence = bind(ctx, "monthly", catch_up_seconds=30, missed="latest",
                   source="latest_quote", instruments=[9])
    controls["sleep"](15)
    callback = Mock()
    reader = lambda boundary: {"instrument_token": 9, "received_at": boundary.isoformat(), "last_price": 100}
    assert list(cadence.run_clock(callback, data_reader=reader, intended_day=DAY.isoformat(), **controls)) == [
        {"status": "skipped", "missed_slots": 1},
    ]
    callback.assert_not_called()
    ctx.client.begin_decision.assert_not_called()
    with pytest.raises(ValueError, match="investment catch-up"):
        bind(ctx, "daily", catch_up_seconds=30)
    with pytest.raises(ValueError, match="investment catch-up"):
        bind(ctx, "weekly", catch_up_seconds=30, source="closed_bar", instruments=[9])


@pytest.mark.parametrize("product", ["MIS", "CNC"])
def test_catch_up_only_submits_investment_proposals(ctx, product):
    controls = clock_context(ctx, seconds=90)
    cadence = bind(ctx, "monthly", catch_up_seconds=30)
    controls["sleep"](15)
    proposal = {"target_kind": "single_instrument", "payload": {"product": product}}
    callback = Mock(return_value={"proposal": proposal, "next_state": {"new": 1}})
    outcome, = cadence.run_clock(callback, intended_day=DAY.isoformat(), **controls)
    assert outcome["catch_up"] is True
    committed = ctx.client.commit_decision.call_args.args[0]
    if product == "MIS":
        assert outcome["reason"] == "catch_up_requires_investment"
        assert committed["proposal"] is None and committed["next_state"] == {"nested": [1]}
    else:
        assert committed["proposal"] == proposal and committed["next_state"] == {"new": 1}


@pytest.mark.parametrize(("holiday", "intended", "actual", "explicit", "key"), [
    ("previous", date(2027, 1, 1), date(2026, 12, 31), None, "monthly:2027-01"),
    ("next", date(2026, 12, 31), date(2027, 1, 1), "2026-12-31", "monthly:2026-12"),
])
def test_monthly_clock_keeps_intended_period_across_month_boundary(ctx, monkeypatch, holiday, intended, actual, explicit, key):
    monkeypatch.setattr(preview.market_session, "verified_session_window",
                        lambda _, day: None if day == intended else (time(9, 15), time(15, 30)))
    opened = datetime.combine(actual, OPEN.time(), timezone.utc)
    controls = clock_context(ctx, seconds=90, day=actual, opened=opened)
    cadence = Cadence(ctx, Trigger(1, "monthly", "NSE", holiday=holiday, catch_up_seconds=30), day=actual.isoformat())
    controls["sleep"](15)
    callback = Mock(return_value={"proposal": None, "next_state": {}})
    assert list(cadence.run_clock(callback, intended_day=explicit, **controls)) == [
        {"status": "noop", "catch_up": True, "missed_slots": 0},
    ]
    callback.assert_called_once()
    inputs = callback.call_args.args[0]
    assert inputs["trigger_key"] == key
    assert inputs["snapshot"]["session"]["intended_date"] == intended.isoformat()
    assert inputs["snapshot"]["session"]["session_date"] == actual.isoformat()


@pytest.mark.parametrize(("code", "safe"), [
    ("DECISION_PERIOD_ALREADY_COMPLETED", True),
    ("DECISION_PREDECESSOR_COMPLETED", True),
    ("DECISION_PERIOD_ALREADY_CLAIMED", False),
])
def test_clock_skips_completed_period_but_preserves_pending_fence(ctx, code, safe):
    controls = clock_context(ctx)
    ctx.client.begin_decision = Mock(side_effect=KiteAlgoWorkerError(
        "period fixture", status_code=409, response_body={"detail": {"rejection_reason": code}}))
    callback = Mock()
    cadence = bind(ctx, "weekly")
    drive = cadence.run_clock(callback, intended_day=DAY.isoformat(), **controls)
    if safe:
        assert list(drive) == [{"status": "skipped", "reason": "decision_already_completed", "missed_slots": 0}]
    else:
        with pytest.raises(KiteAlgoWorkerError) as refused:
            list(drive)
        assert refused.value.rejection_reason == code
    callback.assert_not_called()
    ctx.client.commit_decision.assert_not_called()
