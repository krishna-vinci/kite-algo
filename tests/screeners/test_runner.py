"""Phase 3 F9 acceptance: screener pipeline over deterministic stored data.

- ranking is deterministic: ties break by instrument identity, direction
  applies to scores, top-N boundary is exact;
- missing data is excluded with a typed reason and makes the run partial —
  never a failed match;
- the as-of cutoff never consumes candles after it;
- fundamentals context rides into member values with acquisition metadata;
- screener-only stored fields (change_pct, turnover) are computed from the
  latest completed daily candles.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.screeners.runner import ScreenerPipeline, compute_screener_bucket
from backend.workflows.compiler import compile_document
from backend.workflows.parser import parse_workflow_dict

T0 = datetime(2026, 9, 9, 10, 0, tzinfo=timezone.utc)  # intraday Wednesday


def _screener_doc(rank=True, top_n=None, direction="desc", stage_conditions=None):
    doc = {
        "version": 1,
        "name": "top-momentum",
        "session": "nse_equity",
        "universe": {"union": [{"universe": "my-list"}]},
        "stages": [
            {
                "id": "scan",
                "type": "filter",
                "clock": "candle_close",
                "timeframe": "1d",
                "conditions": stage_conditions
                or {"all": [{"left": {"field": "close"}, "op": "gt", "right": {"value": 90}}]},
            }
        ],
        "alerts": [],
        "screener": {
            "schedule": {"every": "1d", "at": "session_close"},
            **({"rank": {"by": {"field": "change_pct"}, "direction": direction}} if rank else {}),
            **({"top_n": top_n} if top_n else {}),
            "attachments": [],
        },
    }
    return doc


class _Bar:
    def __init__(self, ts, close, volume):
        self.ts = ts
        self.epoch_id = "screener"
        self.open = close
        self.high = close
        self.low = close
        self.close = close
        self.volume = volume
        self.final = True


class _Bars:
    def __init__(self, closes_by_key, *, base=T0, prev_by_key=None, volumes=None):
        self.closes = closes_by_key
        self.prev = prev_by_key or {}
        self.volumes = volumes or {}
        self._base = base

    def recent_bars(self, key, timeframe, limit):
        if key not in self.closes:
            return []
        close = self.closes[key]
        prev_close = self.prev.get(key, close)
        volume = self.volumes.get(key, 1000.0)
        bars = [
            _Bar(self._base + timedelta(days=i), prev_close, volume)
            for i in range(9)
        ]
        bars.append(_Bar(self._base + timedelta(days=9), close, volume))
        return bars


def _evaluate(doc_dict, history, members, *, as_of=T0 + timedelta(days=10), context=None):
    pipeline = ScreenerPipeline(candle_history=history, window_bars=120)
    compiled = compile_document(parse_workflow_dict(doc_dict))
    return pipeline.evaluate(
        compiled.document,
        members,
        as_of=as_of,
        context_loader=(lambda key: (context or {}).get(key)) if context is not None else None,
    )


def test_rank_desc_ties_break_by_instrument_identity():
    history = _Bars({
        "NSE:AAA": 110.0,
        "NSE:BBB": 110.0,
        "NSE:CCC": 105.0,
    }, prev_by_key={"NSE:AAA": 100.0, "NSE:BBB": 100.0, "NSE:CCC": 100.0})
    outcome = _evaluate(_screener_doc(), history, ["NSE:CCC", "NSE:BBB", "NSE:AAA"])
    ranked = sorted((m for m in outcome["members"] if m.passed), key=lambda m: m.rank)
    assert [m.instrument_key for m in ranked] == ["NSE:AAA", "NSE:BBB", "NSE:CCC"]
    assert [m.rank for m in ranked] == [1, 2, 3]
    assert outcome["status"] == "complete"
    assert outcome["coverage"]["qualifying"] == 3


def test_rank_asc_reverses_scores_but_not_ties():
    history = _Bars({
        "NSE:AAA": 105.0,
        "NSE:BBB": 105.0,
        "NSE:CCC": 110.0,
    }, prev_by_key={"NSE:AAA": 100.0, "NSE:BBB": 100.0, "NSE:CCC": 100.0})
    outcome = _evaluate(_screener_doc(direction="asc"), history, ["NSE:AAA", "NSE:BBB", "NSE:CCC"])
    ranked = sorted((m for m in outcome["members"] if m.passed), key=lambda m: m.rank)
    assert [m.instrument_key for m in ranked] == ["NSE:AAA", "NSE:BBB", "NSE:CCC"]
    assert [m.rank for m in ranked] == [1, 2, 3]


def test_top_n_boundary_is_exact_and_deterministic():
    history = _Bars({
        "NSE:A1": 120.0,
        "NSE:A2": 119.0,
        "NSE:A3": 118.0,
        "NSE:A4": 117.0,
    }, prev_by_key={k: 100.0 for k in ["NSE:A1", "NSE:A2", "NSE:A3", "NSE:A4"]})
    outcome = _evaluate(_screener_doc(top_n=2), history, ["NSE:A4", "NSE:A3", "NSE:A2", "NSE:A1"])
    passing = sorted(m.instrument_key for m in outcome["members"] if m.passed)
    assert passing == ["NSE:A1", "NSE:A2"]
    excluded = {m.instrument_key: m for m in outcome["members"] if not m.passed}
    assert excluded["NSE:A3"].exclusion_reason == "beyond_top_n"
    assert excluded["NSE:A3"].rank == 3  # rank recorded even beyond the cut
    assert outcome["status"] == "complete"  # truncation is not missing data


def test_missing_data_is_unavailable_not_a_failed_match():
    history = _Bars({"NSE:HAS": 110.0}, prev_by_key={"NSE:HAS": 100.0})
    outcome = _evaluate(_screener_doc(), history, ["NSE:HAS", "NSE:NODATA"])
    by_key = {m.instrument_key: m for m in outcome["members"]}
    assert by_key["NSE:NODATA"].exclusion_reason == "no_data"
    assert by_key["NSE:NODATA"].matched is None
    assert outcome["coverage"]["unavailable"] == 1
    assert outcome["status"] == "partial"


def test_condition_failure_is_a_valid_negative_not_unavailable():
    # close 90 is NOT > 90 -> failed condition: evaluated, excluded, complete
    history = _Bars({"NSE:FLAT": 90.0}, prev_by_key={"NSE:FLAT": 100.0})
    outcome = _evaluate(_screener_doc(), history, ["NSE:FLAT"])
    member = outcome["members"][0]
    assert member.matched is False
    assert member.exclusion_reason == "condition_filter"
    assert outcome["status"] == "complete"
    assert outcome["coverage"]["qualifying"] == 0


def test_as_of_cutoff_never_consumes_future_candles():
    base = T0
    history = _Bars({"NSE:AAA": 110.0}, prev_by_key={"NSE:AAA": 100.0}, base=base)
    compiled = compile_document(parse_workflow_dict(_screener_doc()))
    pipeline = ScreenerPipeline(candle_history=history, window_bars=120)
    outcome = pipeline.evaluate(
        compiled.document, ["NSE:AAA"], as_of=base + timedelta(days=4)
    )
    candle_ts = datetime.fromisoformat(outcome["members"][0].values["candle_ts"])
    assert candle_ts <= base + timedelta(days=4)


def test_stored_fields_change_pct_and_turnover_are_computed():
    history = _Bars(
        {"NSE:AAA": 110.0},
        prev_by_key={"NSE:AAA": 100.0},
        volumes={"NSE:AAA": 2000.0},
    )
    outcome = _evaluate(_screener_doc(), history, ["NSE:AAA"])
    values = outcome["members"][0].values
    assert values["change_pct"] == pytest.approx(10.0)
    assert values["turnover"] == pytest.approx(220000.0)


def test_fundamentals_metadata_copies_into_values():
    history = _Bars({"NSE:AAA": 110.0}, prev_by_key={"NSE:AAA": 100.0})
    doc = _screener_doc(
        stage_conditions={
            "all": [{"field": "fundamentals.pe_ratio", "op": "lt", "value": 40}]
        }
    )
    context = {
        "NSE:AAA": {
            "fundamentals.pe_ratio": 21.5,
            "fundamentals.acquired_at": "2026-09-01T18:30:00+00:00",
        }
    }
    outcome = _evaluate(doc, history, ["NSE:AAA"], context=context)
    assert outcome["members"][0].passed is True
    assert outcome["members"][0].values["fundamentals.acquired_at"] == "2026-09-01T18:30:00+00:00"
    assert outcome["status"] == "complete"


def test_missing_fundamentals_are_unknown_not_false():
    history = _Bars({"NSE:AAA": 110.0}, prev_by_key={"NSE:AAA": 100.0})
    doc = _screener_doc(
        stage_conditions={
            "all": [{"field": "fundamentals.pe_ratio", "op": "lt", "value": 40}]
        }
    )
    outcome = _evaluate(doc, history, ["NSE:AAA"], context={})
    member = outcome["members"][0]
    assert member.matched is None  # unknown propagates; never a false match
    assert member.passed is False
    assert member.exclusion_reason == "fundamentals_unknown"
    assert outcome["status"] == "partial"


def test_zero_denominator_change_pct_is_unknown():
    history = _Bars(
        {"NSE:AAA": 110.0},
        prev_by_key={"NSE:AAA": 0.0},  # zero previous close
    )
    outcome = _evaluate(_screener_doc(), history, ["NSE:AAA"])
    values = outcome["members"][0].values
    assert values["change_pct"] is None  # E-26: unknown, not exception/0


# ---------------------------------------------------------------------------
# events and consecutive bars from stored history
# ---------------------------------------------------------------------------


class _Series:
    """One daily bar per close, with high/low one point either side."""

    def __init__(self, closes):
        self.closes = closes

    def recent_bars(self, key, timeframe, limit):
        bars = []
        for index, close in enumerate(self.closes):
            bar = _Bar(T0 + timedelta(days=index), close, 1000.0)
            if close is not None:
                bar.high, bar.low = close + 1, close - 1
            bars.append(bar)
        return bars[-limit:]


def _scan(closes, *conditions, groups=None, stage=None, as_of=None, context=None):
    doc = _screener_doc(rank=False, stage_conditions=groups or {"all": list(conditions)})
    doc["stages"][0].update(stage or {})
    outcome = _evaluate(
        doc, _Series(closes), ["NSE:AAA"],
        as_of=as_of or T0 + timedelta(days=len(closes)), context=context,
    )
    return outcome["members"][0]


def _close(op, right):
    return {"left": {"field": "close"}, "op": op, "right": right}


def _sma_cross(op):
    return {
        "left": {"indicator": "sma", "period": 2},
        "op": op,
        "right": {"indicator": "sma", "period": 3},
    }


@pytest.mark.parametrize(
    "op, closes, expected",
    [
        ("crosses_above", [10, 10, 10, 10, 9, 9, 12], True),
        ("crosses_above", [10, 10, 10, 10, 9, 9, 12, 13], False),  # crossed a bar ago
        ("crosses_above", [10, 10, 10, 10, 12], True),  # from equality
        ("crosses_above", [10, 11, 12, 13, 14], False),  # always above
        ("crosses_below", [10, 10, 10, 10, 11, 11, 8], True),
        ("crosses_below", [10, 10, 10, 10, 11, 11, 8, 7], False),
    ],
)
def test_indicator_cross_matches_only_on_the_crossing_bar(op, closes, expected):
    assert _scan(closes, _sma_cross(op)).matched is expected


def test_indicator_cross_without_previous_value_is_unknown():
    member = _scan([10, 10, 12], _sma_cross("crosses_above"))  # slow SMA just warmed up
    assert member.matched is None and member.passed is False
    assert member.exclusion_reason == "insufficient_history"


def test_cross_does_not_see_bars_after_as_of():
    closes = [10, 10, 10, 10, 9, 9, 12]
    member = _scan(closes, _sma_cross("crosses_above"), as_of=T0 + timedelta(days=5))
    assert member.matched is False


@pytest.mark.parametrize("closes, expected", [([99, 100], True), ([100, 101], False), ([101, 102], False)])
def test_fixed_level_cross_keeps_touch_semantics(closes, expected):
    assert _scan(closes, _close("crosses_above", 100)).matched is expected


def test_same_cross_in_two_groups_matches_in_both():
    cross = _close("crosses_above", 100)
    groups = {"all": [cross], "any": [cross, _close("gt", 1000)]}
    assert _scan([99, 101], groups=groups).matched is True
    assert _scan([101, 102], groups=groups).matched is False


def test_cross_against_fundamentals_is_unknown_without_their_history():
    member = _scan(
        [10, 30], _close("crosses_above", {"field": "fundamentals.pe_ratio"}),
        context={"NSE:AAA": {"fundamentals.pe_ratio": 21.5}},
    )
    assert member.matched is None


@pytest.mark.parametrize(
    "op, closes, expected",
    [
        ("rises_pct", [100, 100, 103], True),
        ("rises_pct", [100, 103, 103.5], False),  # the rise was a bar ago
        ("falls_pct", [100, 97], True),
        ("rises_pct", [0, 5], None),
        ("rises_pct", [100], None),
    ],
)
def test_pct_ops_measure_from_the_previous_bar(op, closes, expected):
    assert _scan(closes, _close(op, 2)).matched is expected


@pytest.mark.parametrize(
    "op, level, closes, expected",
    [
        ("breaks_prev_high", "prev_day_high", [100, 102], True),
        ("breaks_prev_high", "prev_day_high", [100, 100.5], False),
        ("breaks_prev_low", "prev_day_low", [100, 98], True),
        ("breaks_prev_low", "prev_day_low", [100, 99.5], False),
        ("breaks_prev_high", "prev_day_high", [100], None),
    ],
)
def test_previous_high_low_come_from_the_previous_bar(op, level, closes, expected):
    assert _scan(closes, _close(op, {"field": level})).matched is expected


@pytest.mark.parametrize(
    "closes, expected",
    [
        ([99, 101, 102, 103], True),
        ([101, 102, 99, 103], False),
        ([101, 102], None),  # fewer than three bars stored
        ([101, None, 102, 103], None),  # a gap is not a match
    ],
)
def test_consecutive_bars_need_every_bar(closes, expected):
    member = _scan(
        closes, _close("gt", 100), stage={"type": "signal", "consecutive_bars": 3}
    )
    assert member.matched is expected


# ---------------------------------------------------------------------------
# schedule buckets
# ---------------------------------------------------------------------------


def test_bucket_intraday_aligns_to_epoch_multiples():
    now = datetime(2026, 9, 9, 10, 7, tzinfo=timezone.utc)
    bucket = compute_screener_bucket(900, None, now)
    assert bucket.timestamp() <= now.timestamp()
    assert int(bucket.timestamp()) % 900 == 0


def test_bucket_daily_uses_ist_wall_clock_session_close():
    now = datetime(2026, 9, 9, 12, 0, tzinfo=timezone.utc)  # 17:30 IST
    bucket = compute_screener_bucket(86400, "session_close", now)
    assert bucket.hour == 10 and bucket.minute == 0  # 15:30 IST == 10:00 UTC
    assert bucket.date() == now.date()


def test_bucket_never_replays_a_previous_session():
    def gate(at):
        return (at.weekday() < 5, "session")

    now = datetime(2026, 9, 12, 12, 0, tzinfo=timezone.utc)  # Saturday
    bucket = compute_screener_bucket(86400, "session_close", now, session_gate=gate)
    assert bucket is None
    assert compute_screener_bucket(3600, "09:30", now, session_gate=gate) is None
    assert compute_screener_bucket(86400, "session_close", now - timedelta(hours=4)) is None


def test_interval_anchor_and_special_hours():
    from datetime import time

    now = datetime(2026, 9, 9, 5, 31, tzinfo=timezone.utc)  # 11:01 IST

    def hours(day):
        return time(9, 15), time(11, 15)

    assert compute_screener_bucket(3600, "09:30", now, session_hours=hours) == now.replace(minute=0)
    assert compute_screener_bucket(3600, "09:30", now, session_hours=lambda day: None) is None
    late = now + timedelta(hours=1)
    assert compute_screener_bucket(3600, "09:30", late, session_hours=hours) is None
    assert compute_screener_bucket(86400, "session_close", late, session_hours=hours) == now.replace(minute=45)
    assert compute_screener_bucket(7 * 86400, "09:30", now, activated_at=now - timedelta(days=1)) is None


def test_bucket_gate_never_active_returns_none():
    now = datetime(2026, 9, 12, 12, 0, tzinfo=timezone.utc)
    bucket = compute_screener_bucket(
        86400, "session_close", now, session_gate=lambda at: (False, "x")
    )
    assert bucket is None


def test_saved_strength_scan_uses_completed_weeks_and_volume():
    from sdk.python.examples.ranked_scan import strength_scan

    class History:
        def recent_bars(self, key, timeframe, limit):
            bars = [_Bar(T0 - timedelta(days=i), 100 - i, 100) for i in range(30, 0, -1)]
            bars += [_Bar(T0, 120, 500 if key != "quiet" else 100)]
            forming = _Bar(T0 + timedelta(hours=1), 1, 1)
            forming.final = False
            return bars[-2:] if key == "cold" else bars + [forming]

    scan = strength_scan("my-list")
    daily = _evaluate(_screener_doc(), History(), ["strong"], as_of=T0)
    assert "weekly_close_dates" not in daily["data_freshness"]
    assert "weekly_change_pct" not in daily["members"][0].values
    outcome = _evaluate(scan, History(), ["strong", "quiet", "cold"], as_of=T0 + timedelta(hours=1))
    strong, quiet, cold = outcome["members"]
    assert strong.passed and strong.rank == 1
    assert strong.values["weekly_change_pct"] == pytest.approx(100 * (97 / 90 - 1))
    assert strong.values["close"] == 120
    assert not quiet.passed and quiet.exclusion_reason == "condition_filter"
    assert cold.matched is None
    assert outcome["status"] == "partial"


def test_rotation_binds_full_pool_including_filtered_members_and_requires_quality():
    import json
    from pathlib import Path
    from examples.hosted_platform.autonomy import monthly_rotation

    scan = json.loads(Path(monthly_rotation.__file__).with_suffix(".scan.json").read_text())
    members = ["NSE:C", "NSE:A", "NSE:B"]

    class History:
        def recent_bars(self, key, timeframe, limit):
            return [_Bar(T0 - timedelta(days=i), 100 - i * (2 if key == "NSE:B" else 1), 100)
                    for i in reversed(range(18))]

    context = {k: {"fundamentals.latest_roce_pct": 10 if k == "NSE:C" else 18} for k in members}
    outcome = _evaluate(scan, History(), members, as_of=T0, context=context)
    assert outcome["status"] == "complete"
    assert [row.rank for row in outcome["members"]] == [None, 2, 1]
    assert outcome["data_freshness"]["input_members_sha256"] == monthly_rotation._digest(sorted(members))
    del context["NSE:C"]
    partial = _evaluate(scan, History(), members, as_of=T0, context=context)
    assert partial["status"] == "partial"
    assert "input_members_sha256" not in partial["data_freshness"]


def test_daily_scan_never_crosses_over_a_missing_session_or_uses_a_forming_bar():
    history = _Series([95, 105, 110])
    doc = _screener_doc(rank=False, stage_conditions={"all": [_close("crosses_above", 100)]})
    calls = []
    today = T0.date() + timedelta(days=1)

    def days(at, limit):
        calls.append(at)
        return [today, today - timedelta(days=1)]

    history.completed_nse_days = days
    result = _evaluate(doc, history, ["NSE:A", "NSE:B"])
    assert len(calls) == 1
    assert all(m.matched for m in result["members"])  # 110 is still forming
    history.completed_nse_days = lambda at, limit: [today, today - timedelta(days=2)]
    result = _evaluate(doc, history, ["NSE:A"])
    assert result["status"] == "partial"
    assert result["members"][0].matched is None
