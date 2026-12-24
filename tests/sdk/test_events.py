from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kite_algo_worker.cadence import Cadence, Trigger
from kite_algo_worker.events import EventSource

OPEN = datetime(2026, 12, 17, 3, 45, tzinfo=timezone.utc)


@pytest.fixture
def session():
    saved = dict(state={}, watermark={}, revision=0)
    client = SimpleNamespace(
        preview_cadence=lambda spec, day: dict(status="ready", first_at=OPEN.isoformat(),
            cutoff=(OPEN + timedelta(hours=6)).isoformat(), session_date=day),
        decision_checkpoint=lambda *a, **kw: saved.copy(),
        get_owned_work=Mock(),
    )

    def begin(body, **kw):
        saved["watermark"] = body["watermark"]
        return dict({**saved, **body}, evaluation_id="session:1:2026-12-17:0", status="claimed",
                    lease_epoch=1, decision_time=OPEN.isoformat())

    def commit(body, **kw):
        saved.update(state=body["next_state"], revision=saved["revision"] + 1)
        return {"status": "noop"}

    client.begin_decision = Mock(side_effect=begin)
    client.commit_decision = Mock(side_effect=commit)
    return SimpleNamespace(client=client, session=SimpleNamespace(market_open=lambda **kw: True),
        run=SimpleNamespace(config=SimpleNamespace(account_scope="paper"), session_nonce="fixture"),
        template_id="hosted:setup", run_id="job", execution_mode="paper")


def source(ctx, kind):
    return EventSource(Cadence(ctx, Trigger(1, "event", "NSE", event_kind=kind), day="2026-12-17"))


def test_restart_preserves_crossing_and_guards_revision(session):
    callback = Mock(return_value={"proposal": None, "next_state": {"calls": 1}})
    args = dict(callback=callback, instrument_token=7, threshold=10, occurred_at=OPEN, now=OPEN)
    source(session, "price").price(price=9, revision=1, **args)
    callback.assert_not_called()
    source(session, "price").price(price=10, revision=2, **args)
    assert callback.call_args.args[0]["event"]["direction"] == "up"
    assert source(session, "price").price(price=10, revision=2, **args)["status"] == "duplicate"
    with pytest.raises(ValueError, match="conflicting"):
        source(session, "price").price(price=8, revision=2, **args)
    with pytest.raises(ValueError, match="order"):
        source(session, "price").price(price=9, revision=1, **args)
    source(session, "price").price(price=11, revision=3, **args)
    callback.assert_called_once()
    source(session, "price").price(price=9, revision=4, **args)
    assert callback.call_args.args[0]["state"] == {"calls": 1}
    assert callback.call_args.args[0]["event"]["direction"] == "down"


def test_screener_membership(session):
    callback = Mock(return_value={"proposal": None, "next_state": {}})
    args = dict(callback=callback, name="rank", occurred_at=OPEN, now=OPEN)
    source(session, "screener").screener(members=[1, 3], revision=1, **args)
    source(session, "screener").screener(members=[2, 3], revision=2, **args)
    assert callback.call_args.args[0]["event"] == {"entered": (2,), "left": (1,)}


def test_indicator_bar_must_be_final_and_fresh(session):
    callback = Mock(return_value={"proposal": None, "next_state": {}})
    args = dict(callback=callback, name="sma20-1m", instrument_token=1, value=9, closed_at=OPEN)
    with pytest.raises(ValueError, match="completed"):
        source(session, "indicator").indicator(is_complete=False, now=OPEN, **args)
    source(session, "indicator").indicator(is_complete=True, now=OPEN + timedelta(seconds=6), **args)
    for _ in range(2):
        source(session, "indicator").indicator(is_complete=True, now=OPEN, **args)
    callback.assert_called_once()


@pytest.fixture
def book(session):
    result = dict(strategy_run_id="job", strategy_id="setup", account_id="paper", execution_environment="paper",
        coverage="known", observed_at=OPEN, projection=dict(published=True, fresh=True, projection_version=1, last_rebuild_at=OPEN),
        positions=[dict(instrument_token=7, product="CNC", net_quantity=4, identity_kind="canonical", identity_key="stock")],
        recent_fills=dict(since=OPEN, truncated=False, events=[dict(event_id="a"*64, instrument_token=7, product="CNC",
                          signed_quantity=4, occurred_at=OPEN)]))
    session.client.get_owned_work.return_value = result
    return result


def test_position_projection_republication_and_flat_delta(session, book):
    callback = Mock(return_value={"proposal": None, "next_state": {}})
    book["projection"]["last_rebuild_at"] = OPEN - timedelta(days=1)
    source(session, "position").poll_owned(callback, now=OPEN)
    later = OPEN + timedelta(seconds=1)
    book["projection"]["last_rebuild_at"] = later
    source(session, "position").poll_owned(callback, now=later)
    callback.assert_not_called()
    book["positions"] = []
    book["projection"].update(projection_version=2, fresh=False)
    with pytest.raises(ValueError, match="coverage"):
        source(session, "position").poll_owned(callback, now=later)
    book["projection"]["fresh"] = True
    source(session, "position").poll_owned(callback, now=later)
    assert callback.call_args.args[0]["event"]["deltas"][0]["quantity"] == -4


def test_fill_feedback_is_scoped_bounded_and_nonrecursive(session, book):
    callback = Mock(return_value={"proposal": None, "next_state": {}})
    for _ in range(2):
        source(session, "fill").poll_owned(callback, now=OPEN)
    callback.assert_called_once()
    assert callback.call_args.args[0]["event"]["signed_quantity"] == 4
    session.client.get_owned_work.assert_called_with("job", include_recent_fills=True, fills_since=OPEN.isoformat())
    book["recent_fills"]["truncated"] = True
    with pytest.raises(ValueError, match="backlog"):
        source(session, "fill").poll_owned(callback, now=OPEN)
    book["execution_environment"] = "live"
    with pytest.raises(ValueError, match="scope"):
        source(session, "fill").poll_owned(callback, now=OPEN)
    book["execution_environment"] = "paper"
    book["recent_fills"]["truncated"] = False
    book["recent_fills"]["events"][0]["event_id"] = "b"*64
    callback.return_value = dict(proposal={"target_kind": "order"}, next_state={})
    with pytest.raises(ValueError, match="recursively"):
        source(session, "fill").poll_owned(callback, now=OPEN)
    session.client.commit_decision.assert_called_once()


def test_fills_after_downtime_rebuild_state_once_without_replaying_trades(session, book):
    callback = Mock(return_value={"proposal": None, "next_state": {"units": 4}})
    later = OPEN + timedelta(minutes=8)
    book["observed_at"] = later
    page = book["recent_fills"]
    page["since"] = later - timedelta(minutes=1)
    with pytest.raises(ValueError, match="incomplete"):
        source(session, "fill").poll_owned(callback, now=later)
    page["since"] = OPEN
    source(session, "fill").poll_owned(callback, now=later)
    assert callback.call_args.args[0]["event"]["filled_at"] == OPEN.isoformat()
    assert session.client.decision_checkpoint()["state"]["units"] == 4
    page.update(since=OPEN, events=[])
    source(session, "fill").poll_owned(callback, now=later)
    session.client.get_owned_work.assert_called_with(
        "job", include_recent_fills=True, fills_since=page["since"].isoformat(),
    )
    callback.assert_called_once()
    assert session.client.commit_decision.call_args.args[0]["proposal"] is None


def test_crash_midway_through_old_fill_page_resumes_from_consumed_fill(session, book):
    later = OPEN + timedelta(minutes=10)
    book["observed_at"] = later
    events = book["recent_fills"]["events"]
    events[0]["occurred_at"] = OPEN + timedelta(minutes=2)
    events.append(dict(events[0], event_id="b"*64, occurred_at=OPEN + timedelta(minutes=3)))
    result = dict(proposal=None, next_state={})
    callback = Mock(side_effect=[result, RuntimeError("worker died"), result])
    with pytest.raises(RuntimeError, match="worker died"):
        source(session, "fill").poll_owned(callback, now=later)
    since = OPEN + timedelta(minutes=1)
    book["recent_fills"]["since"] = since
    results = source(session, "fill").poll_owned(callback, now=later)
    session.client.get_owned_work.assert_called_with("job", include_recent_fills=True, fills_since=since.isoformat())
    assert [r["status"] for r in results] == ["duplicate", "noop"]
    assert session.client.commit_decision.call_count == 2

def test_warming_does_not_advance_fill_cursor(session, book):
    feedback = source(session, "fill")
    feedback.cadence.readiness = Mock(side_effect=[False, True])
    callback = Mock(return_value=dict(proposal=None, next_state={}))
    assert feedback.poll_owned(callback, now=OPEN)[0]["status"] == "warming"
    session.client.begin_decision.assert_not_called()
    assert feedback.poll_owned(callback, now=OPEN)[0]["status"] == "noop"
    callback.assert_called_once()


def test_published_scan_membership_duplicate_after_restart(session):
    from kite_algo_worker.screening import RankedScan

    callback = Mock(return_value={"proposal": None, "next_state": {}})
    tokens = {"A": 1, "B": 2}
    for i, keys in enumerate([("A",), ("B",)]):
        stamp = (OPEN + timedelta(seconds=i)).isoformat()
        scan = RankedScan("workflow", str(i), 3, stamp, stamp, {}, {}, {}, keys)
        scan.notify(source(session, "screener"), callback, tokens, now=stamp)
        repeated = scan.notify(source(session, "screener"), callback, tokens, now=stamp)
        assert repeated["status"] == "duplicate"
    callback.assert_called_once()
    assert callback.call_args.args[0]["event"] == {"entered": (2,), "left": (1,)}
