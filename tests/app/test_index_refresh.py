import asyncio
from datetime import datetime, timedelta

from backend.app import schedulers
from backend.market.market_hours import IST


def test_preopen_catchup_and_retry_only_incomplete_lists(monkeypatch):
    now = datetime(2026, 12, 21, 8, 43, tzinfo=IST)
    sleeps = []
    calls = []
    good = set()
    quotes = []

    async def sleep(delay):
        nonlocal now
        sleeps.append(delay)
        if len(sleeps) == 3:
            raise asyncio.CancelledError
        now += timedelta(seconds=delay)

    def refresh(lists):
        calls.append(set(lists))
        good.update(lists)
        if len(calls) == 1:
            good.remove("NiftyBank")
            return {"status": "partial_success"}
        return {"status": "success"}

    monkeypatch.setattr(
        schedulers,
        "get_index_refresh_state",
        lambda name: dict(
            complete=name in good,
            last_success_at=now,
            last_live_refresh_at=now if name in quotes else None,
        ),
    )
    monkeypatch.setattr(schedulers, "refresh_supported_indices", refresh)
    monkeypatch.setattr(
        schedulers,
        "refresh_live_metrics_for_indices",
        lambda names: quotes.extend(names) or {"status": "success"},
    )
    asyncio.run(
        schedulers._schedule_daily_index_refresh(now_fn=lambda: now, sleep_fn=sleep)
    )
    assert calls == [{"Nifty50", "Nifty500", "NiftyBank"}, {"NiftyBank"}]
    assert quotes == ["Nifty50", "NiftyBank"]
    assert sleeps[:2] == [1, 300]
    assert sleeps[2] > 23 * 3600
    assert schedulers._preopen_slot(now.replace(hour=10), 8, 40, False).day == 22
