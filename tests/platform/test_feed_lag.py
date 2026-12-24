from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from backend.platform.status import (
    FeedLagTracker,
    lag_state,
    market_data_view,
    sample_feed_lag,
    tick_lag_seconds,
)

NOW = datetime(2026, 12, 14, 10, 0, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "lag,state",
    [(None, "unknown"), (0.0, "ok"), (2.99, "ok"), (3.0, "behind"), (10.0, "behind"), (10.01, "stale"), (25.0, "stale")],
)
def test_lag_state_thresholds(lag, state) -> None:
    assert lag_state(lag) == state


def test_tick_lag_is_received_minus_exchange_time() -> None:
    tick = {"received_at": NOW.isoformat(), "exchange_timestamp": (NOW - timedelta(seconds=4.5)).isoformat()}
    assert tick_lag_seconds(tick) == pytest.approx(4.5)
    assert tick_lag_seconds({"received_at": NOW.isoformat()}) is None
    assert tick_lag_seconds(None) is None
    skewed = {"received_at": NOW.isoformat(), "exchange_timestamp": (NOW + timedelta(seconds=2)).isoformat()}
    assert tick_lag_seconds(skewed) == 0.0


def test_p95_over_a_60_second_window() -> None:
    tracker = FeedLagTracker()
    for i in range(100):
        tracker.record(float(i), at=100.0 + i * 0.5)  # 50 s of samples 0..99
    assert tracker.p95(now=150.0) == 94.0
    assert tracker.p95(now=100.0 + 200) is None  # everything aged out
    tracker.record(30.0, at=500.0)
    tracker.record(1.0, at=520.0)
    assert tracker.p95(now=530.0) == 30.0
    assert tracker.p95(now=570.0) == 1.0  # the 30 s sample left the 60 s window


def test_market_data_view_exposes_lag_fields_only_with_a_spot_reader() -> None:
    runtime = {"status": "healthy", "last_tick_at": NOW.isoformat()}
    tick = {"received_at": NOW.isoformat(), "exchange_timestamp": (NOW - timedelta(seconds=12)).isoformat()}
    tracker = FeedLagTracker()

    async def view(**kwargs):
        return await market_data_view(reader=lambda: runtime, now=NOW, **kwargs)

    plain = asyncio.run(view())
    assert "exchange_lag_s" not in plain
    full = asyncio.run(view(spot_reader=lambda: tick, tracker=tracker))
    assert full["exchange_lag_s"] == pytest.approx(12.0)
    assert full["lag_p95_s"] == pytest.approx(12.0)
    assert full["lag_state"] == "stale" and full["state"] == "ok"


def test_unreadable_spot_tick_reports_unknown_not_an_error() -> None:
    def broken():
        raise RuntimeError("redis down")

    assert asyncio.run(sample_feed_lag(broken, tracker=FeedLagTracker())) is None
    view = asyncio.run(
        market_data_view(reader=lambda: {"status": "healthy", "last_tick_at": NOW.isoformat()}, now=NOW,
                         spot_reader=broken, tracker=FeedLagTracker())
    )
    assert view["exchange_lag_s"] is None and view["lag_state"] == "unknown"
