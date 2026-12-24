import asyncio
from datetime import datetime, timedelta

from backend.app import schedulers
from backend.market.market_hours import IST


def test_late_start_repairs_only_missed_roster_and_backs_off(monkeypatch):
    now = datetime(2026, 12, 21, 10, 12, tzinfo=IST)
    sleeps, calls = [], []

    async def sleep(delay):
        nonlocal now
        sleeps.append(delay)
        if len(sleeps) == 3:
            raise asyncio.CancelledError
        now += timedelta(seconds=delay)

    def state(name):
        missed = name == "Nifty500" and len(calls) < 2
        return dict(complete=True, last_success_at=now - timedelta(days=int(missed)),
                    last_live_refresh_at=now)

    monkeypatch.setattr(schedulers, "get_index_refresh_state", state)
    monkeypatch.setattr(schedulers, "refresh_supported_indices", lambda names: calls.append(names))
    asyncio.run(schedulers._schedule_daily_index_refresh(now_fn=lambda: now, sleep_fn=sleep))
    assert calls == [["Nifty500"], ["Nifty500"]]
    assert sleeps == [1, 1800, 21 * 3600 + 58 * 60 - 1]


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


def test_daily_check_repairs_before_quotes_and_skips_already_dated_reports(monkeypatch):
    now = datetime(2026, 12, 21, 8, 40, tzinfo=IST)
    month = now.date().replace(month=11, day=30)
    calls = []
    state = dict(complete=True, last_success_at=now, needs_review=True)

    def monthly(names, target):
        calls.append(("report", names, target))
        state.update(needs_review=False, baseline_as_of_date=month)
        return []

    def quotes(names):
        calls.append(("quotes", names))
        state["last_live_refresh_at"] = now
        return {"status": "success"}

    monkeypatch.setattr(
        schedulers, "get_index_refresh_state", lambda name: state.copy()
    )
    monkeypatch.setattr(schedulers, "refresh_monthly_baselines", monthly)
    monkeypatch.setattr(schedulers, "refresh_live_metrics_for_indices", quotes)
    for _ in range(2):
        assert (
            asyncio.run(schedulers._refresh_index_lists(["Nifty50"], now.date())) == []
        )
    assert calls == [("report", ["Nifty50"], month), ("quotes", ["Nifty50"])]
