"""Scans that read today's prices, candles within the day, delivery and options."""

from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.screeners import runner
from backend.screeners.market_reads import MarketReads
from backend.screeners.runner import NIFTY, ScreenerPipeline
from backend.workflows.compiler import WorkflowValidationError, compile_document
from backend.workflows.option_archive import Sample
from backend.workflows.parser import document_to_yaml, parse_workflow_dict, parse_workflow_yaml
from tests.screeners.test_scan_rules import CLOSE, IST, LAST, History, rule

TODAY = LAST + timedelta(days=3)  # Monday, a trading day
HOURS = (time(9, 15), time(15, 30))


def at(hour, minute=0, day=TODAY):
    return datetime.combine(day, time(hour, minute), IST)


class Days(History):
    """Completed days up to the evening before, and today once it has closed."""

    def completed_nse_days(self, as_of, limit):
        local = as_of.astimezone(IST)
        days, day = [], local.date() if local.time() >= HOURS[1] else local.date() - timedelta(days=1)
        while len(days) < limit:
            if day.weekday() < 5:
                days.append(day)
            day -= timedelta(days=1)
        return days


def stock(last, *, previous, open_=None, high=None, low=None, volume=500, traded=None):
    return {
        "last_price": last, "volume": volume, "last_trade_time": (traded or at(11)).replace(tzinfo=None),
        "ohlc": {"open": open_ or last, "high": high or last, "low": low or last, "close": previous},
    }


class Kite:
    def __init__(self, quotes=None, candles=None):
        self.quotes, self.candles, self.asked = quotes or {}, candles or {}, []
        self.kite = self

    def quote(self, keys):
        self.asked.append(("quote", len(keys)))
        return {key: self.quotes[key] for key in keys if key in self.quotes}

    async def fetch_raw_records(self, token, interval, start, end):
        self.asked.append((interval, token))
        return self.candles.get(token, [])


def candles(closes, *, day=TODAY, minutes=15, highs=None, skip=()):
    rows = []
    for index, close in enumerate(closes):
        if index in skip:
            continue
        start = at(9, 15, day) + timedelta(minutes=minutes * index)
        rows.append({"date": start, "open": close, "high": (highs or closes)[index], "low": close, "close": close, "volume": 10})
    return rows


def reads(kite, tokens=None, http=None):
    return MarketReads(
        quote=kite.quote, token_for=(tokens or {}).get, ingestion=lambda: kite, http=http,
        hours=lambda day: HOURS if day.weekday() < 5 else None,
    )


def document(daily, intraday=None, size="15minute", **screener):
    stages = [{"id": "scan", "type": "filter", "clock": "candle_close", "timeframe": "day", "conditions": daily}]
    if intraday:
        stages.append({"id": "now", "type": "filter", "clock": "candle_close", "timeframe": size,
                       "input": "scan", "conditions": intraday})
    return compile_document(parse_workflow_dict({
        "version": 1, "name": "scan", "session": "nse_equity", "instruments": ["NSE:A"],
        "stages": stages, "alerts": [], "screener": screener,
    })).document


@contextmanager
def refused(message):
    with pytest.raises(WorkflowValidationError) as caught:
        yield
    assert message in " ".join(issue.message for issue in caught.value.issues)


def run(doc, history, market, now, **kwargs):
    outcome = ScreenerPipeline(candle_history=history, market=market, **kwargs).evaluate(
        doc, [key for key in history.bars if key != NIFTY], as_of=now)
    return outcome, {member.instrument_key: member for member in outcome["members"]}


# -- today so far -----------------------------------------------------------

ABOVE = {"all": [rule(CLOSE, "crosses_above", 100)]}


def test_todays_price_so_far_is_an_unfinished_last_candle():
    history = Days({"NSE:A": [90, 95, 98], "NSE:B": [90, 95, 98]})
    kite = Kite({"NSE:A": stock(103, previous=98), "NSE:B": stock(99, previous=98)})
    outcome, members = run(document(ABOVE, live=True), history, reads(kite), at(11))
    assert (members["NSE:A"].matched, members["NSE:B"].matched) == (True, False)
    assert members["NSE:A"].values["change_pct"] == pytest.approx(100 * (103 / 98 - 1))
    assert members["NSE:A"].values["so_far"] == at(11).astimezone(timezone.utc).isoformat()
    assert outcome["data_freshness"]["today_so_far"] and outcome["status"] == "complete"
    assert kite.asked == [("quote", 2)]  # one request for the whole list
    # Without the setting the same scan reads only completed days.
    assert run(document(ABOVE), history, reads(kite), at(11))[1]["NSE:A"].matched is False


def test_before_the_open_and_on_a_holiday_there_is_no_today():
    history = Days({"NSE:A": [90, 95, 103]})
    for now in (at(9), at(11, day=LAST + timedelta(days=1))):
        kite = Kite()
        assert run(document(ABOVE, live=True), history, reads(kite), now)[1]["NSE:A"].values["close"] == 103
        assert kite.asked == []


def test_after_the_close_today_is_still_read_once():
    history = Days({"NSE:A": [90, 95, 98]})  # today's stored candle has not arrived yet
    kite = Kite({"NSE:A": stock(103, previous=98)})
    _, members = run(document(ABOVE, live=True), history, reads(kite), at(15, 40))
    assert members["NSE:A"].matched is True


def test_a_stock_without_a_usable_price_today_is_unknown():
    history = Days({"NSE:A": [90, 95, 98], "NSE:OLD": [90, 95, 98], "NSE:SPLIT": [900, 950, 980]})
    kite = Kite({"NSE:A": stock(103, previous=98), "NSE:OLD": stock(103, previous=98, traded=at(15, day=LAST)),
                 "NSE:SPLIT": stock(103, previous=98)})
    outcome, members = run(document(ABOVE, live=True), history, reads(kite), at(11))
    assert members["NSE:OLD"].exclusion_reason == "no_price_today"
    assert members["NSE:SPLIT"].exclusion_reason == "price_basis_changed"
    assert outcome["status"] == "partial" and outcome["coverage"]["unavailable"] == 2


# -- candles within the day ---------------------------------------------------

ANY = {"all": [rule(CLOSE, "gt", 1)]}
BREAKOUT = {"all": [rule(CLOSE, "crosses_above", {"indicator": "opening_high", "minutes": 30})]}


def test_only_stocks_that_meet_the_daily_rules_are_read():
    history = Days({"NSE:A": [120, 120], "NSE:B": [80, 80]})
    days = candles([100] * 25, day=LAST)
    kite = Kite(candles={1: days + candles([100, 104, 103, 106]), 2: days})
    outcome, members = run(
        document({"all": [rule(CLOSE, "gt", 100)]}, BREAKOUT), history, reads(kite, {"NSE:A": 1, "NSE:B": 2}), at(10, 16))
    assert members["NSE:A"].passed and members["NSE:B"].exclusion_reason == "condition_filter"
    assert kite.asked == [("15minute", 1)]
    assert members["NSE:A"].values["intraday_ts"] == at(10, 15).astimezone(timezone.utc).isoformat()
    check = members["NSE:A"].values["checks"][-1]
    assert (check["candles"], check["limit"], check["shown"]) == ("15minute", 104, "106")
    assert "high of the first 30 minutes" in check["rule"]
    assert outcome["status"] == "complete"


def test_an_unfinished_candle_does_not_count():
    history = Days({"NSE:A": [120, 120]})
    kite = Kite(candles={1: candles([100] * 25, day=LAST) + candles([100, 104, 103, 106])})
    _, members = run(document(ANY, BREAKOUT), history, reads(kite, {"NSE:A": 1}), at(10, 14))
    assert members["NSE:A"].matched is False


@pytest.mark.parametrize("now, skip, reason", [
    (at(9, 20), (), "no_candle_yet"),        # yesterday's last candle is not today's signal
    (at(10, 16), (2,), "insufficient_history"),  # nothing is compared across a missing candle
    (at(10, 16), (3,), "no_intraday_candles"),   # the newest one is missing
])
def test_missing_candles_are_unknown_not_a_miss(now, skip, reason):
    history = Days({"NSE:A": [120, 120]})
    kite = Kite(candles={1: candles([100] * 25, day=LAST) + candles([100, 104, 103, 106], skip=skip)})
    outcome, members = run(document(ANY, BREAKOUT), history, reads(kite, {"NSE:A": 1}), now)
    assert (members["NSE:A"].matched, members["NSE:A"].exclusion_reason) == (None, reason)
    assert outcome["status"] == "partial"


def test_a_long_list_checks_the_best_ranked_and_says_so(monkeypatch):
    monkeypatch.setattr(runner, "MAX_INTRADAY_STOCKS", 1)
    history = Days({"NSE:A": [100, 101], "NSE:B": [100, 109]})
    kite = Kite(candles={token: candles([100] * 25, day=LAST) for token in (1, 2)})
    outcome, members = run(
        document(ANY, ANY, rank={"by": {"field": "change_pct"}}), history,
        reads(kite, {"NSE:A": 1, "NSE:B": 2}), at(20, day=LAST))
    assert members["NSE:B"].passed and members["NSE:A"].exclusion_reason == "intraday_limit"
    assert kite.asked == [("15minute", 2)] and outcome["status"] == "partial"


@pytest.mark.parametrize("left, message", [
    ({"field": "change_pct"}, "daily value"),
    ({"indicator": "vs_nifty", "period": 5}, "daily candles"),
    ({"indicator": "sma", "period": 5, "candles": "week"}, "daily candles"),
])
def test_daily_rules_are_refused_on_smaller_candles(left, message):
    with refused(message):
        document(ANY, {"all": [rule(left, "gt", 1)]})


def test_a_rule_on_the_first_minutes_needs_smaller_candles():
    with refused("within the day"):
        document(BREAKOUT)
    with refused("daily candles or"):
        document(ANY, ANY, size="minute")


def test_past_results_refuse_what_was_not_stored():
    pipeline = ScreenerPipeline(candle_history=Days({"NSE:A": [100, 101]}))
    with pytest.raises(ValueError, match="not stored"):
        pipeline.past_results(document(ANY, ANY), ["NSE:A"], as_of=at(11))


def test_the_live_setting_survives_a_round_trip():
    doc = document(ANY, live=True)
    assert parse_workflow_yaml(document_to_yaml(doc)).screener.live is True
    assert "live" not in document(ANY).screener.to_document_dict()


# -- delivery -----------------------------------------------------------------


class Files:
    """The exchange's daily files: delivery percentages per day."""

    def __init__(self, percents, dated=None):
        self.percents, self.dated, self.asked = percents, dated or {}, []

    def get(self, url, **_kwargs):
        day = datetime.strptime(url[-12:-4], "%d%m%Y").date()
        self.asked.append(day)
        if day not in self.percents:
            return SimpleNamespace(status_code=404, text="")
        stamp = self.dated.get(day, day).strftime("%d-%b-%Y")
        rows = [f"A, EQ, {stamp}, 100, {self.percents[day]}", f"GOVT, GS, {stamp}, 100, -", f"NODATA, EQ, {stamp}, 100, -"]
        return SimpleNamespace(status_code=200, text="\n".join(["SYMBOL, SERIES, DATE1, TTL_TRD_QNTY, DELIV_PER", *rows]))


DELIVERY = {"indicator": "delivery"}
UNUSUAL = {"all": [rule(DELIVERY, "gt", {"multiply": [{"indicator": "delivery_average", "period": 2}, 1.5]})]}


def test_delivery_is_the_day_before_and_its_average_leaves_that_day_out():
    history = Days({"NSE:A": [100] * 6})
    percents = {LAST: 10, LAST - timedelta(days=1): 60, LAST - timedelta(days=2): 30, LAST - timedelta(days=3): 40}
    files = Files(percents)
    market = reads(Kite(), http=files)
    _, members = run(document(UNUSUAL), history, market, at(8))  # judged at Friday's close: Thursday's 60 against 35
    assert members["NSE:A"].matched is True
    check = members["NSE:A"].values["checks"][0]
    assert (check["value"], check["shown"], check["limit"]) == (60, "60%", 52.5)
    assert LAST not in files.asked  # that night's file was not out at the close
    before = len(files.asked)
    run(document(UNUSUAL), history, market, at(8))
    assert len(files.asked) == before  # kept in memory


def test_delivery_that_is_not_published_or_wrongly_dated_is_unknown():
    history = Days({"NSE:A": [100] * 6})
    thursday = LAST - timedelta(days=1)
    for files in (Files({}), Files({thursday: 60}, dated={thursday: LAST})):
        _, members = run(document({"all": [rule(DELIVERY, "gt", 50)]}), history, reads(Kite(), http=files), at(8))
        assert (members["NSE:A"].matched, members["NSE:A"].exclusion_reason) == (None, "delivery_unknown")


# -- options --------------------------------------------------------------------


class Archive:
    def __init__(self, samples):
        self._samples = samples

    def current(self, now, hours, last_session):
        return self._samples

    def iv_rank(self, sample):
        return None, 4

    def values(self, sample, key):
        return {**sample.chain, **sample.contracts.get(key, {})}


def sample(minute, **contracts):
    slot = at(11, minute).astimezone(timezone.utc)
    return Sample(slot, slot + timedelta(seconds=20), "2026-12-01", (), {f"NFO:{k}": v for k, v in contracts.items()}, {"option.pcr": 1.2})


def options(conditions, samples, **screener):
    doc = document(conditions, **screener)
    pipeline = ScreenerPipeline(candle_history=Days({}), market=reads(Kite()), options=Archive(samples))
    outcome = pipeline.evaluate(doc, ["NFO:CALL", "NFO:PUT"], as_of=at(11, 6))
    return outcome, {member.instrument_key: member for member in outcome["members"]}


def field(name):
    return {"field": f"option.{name}"}


def test_an_option_scan_reads_the_recorded_samples():
    samples = [
        sample(0, CALL={"option.premium": 90, "option.oi_change_pct": 8}, PUT={"option.premium": 50, "option.oi_change_pct": 12}),
        sample(5, CALL={"option.premium": 80, "option.oi_change_pct": 15}, PUT={"option.premium": 45, "option.oi_change_pct": 14}),
    ]
    outcome, members = options(
        {"all": [rule(field("oi_change_pct"), "crosses_above", 10), rule(field("pcr"), "gt", 1)]}, samples,
        rank={"by": field("premium")})
    assert members["NFO:CALL"].passed and members["NFO:PUT"].matched is False
    assert members["NFO:CALL"].values["close"] == 80
    assert [check["shown"] for check in members["NFO:CALL"].values["checks"]] == ["15%", "1.20"]
    assert outcome["status"] == "complete" and outcome["data_freshness"]["iv_rank_sessions"] == 4


def test_old_missing_or_unknown_option_data_is_never_a_miss():
    above = {"all": [rule(field("iv"), "gt", 10)]}
    outcome, members = options(above, [])
    assert members["NFO:CALL"].exclusion_reason == "option_data_old" and outcome["status"] == "failed"
    outcome, members = options(above, [sample(5, CALL={"option.iv": 12, "option.premium": 5})])
    assert members["NFO:CALL"].passed and members["NFO:PUT"].exclusion_reason == "no_option_data"
    assert outcome["status"] == "partial"
    _, members = options({"all": [rule(field("iv_rank"), "gt", 10)]}, [sample(5, CALL={"option.premium": 5}, PUT={})])
    assert members["NFO:CALL"].exclusion_reason == "condition_unknown"  # history is still being built


def test_option_and_stock_rules_do_not_mix():
    with refused("option numbers only"):
        document({"all": [rule(field("iv"), "gt", 10), rule(CLOSE, "gt", 1)]})
    with refused("five-minute sample"):
        document({"all": [rule(field("iv"), "gt", 10)]}, live=True)
    with refused("under Options"):
        compile_document(parse_workflow_dict({
            "version": 1, "name": "a", "session": "nse_equity", "instruments": ["NFO:X"],
            "stages": [{"id": "s", "type": "signal", "clock": "candle_close", "timeframe": "5minute",
                        "conditions": [rule(field("iv"), "gt", 10)]}],
            "alerts": [{"id": "a", "source": "s", "trigger": "on_transition"}],
        }))


# -- company dates ------------------------------------------------------------


class Exchange:
    """The two public lists, as the exchange writes them."""

    def __init__(self, meetings=(), actions=(), broken=False):
        self.lists, self.broken, self.asked = {"event-calendar": meetings, "corporates-corporateActions": actions}, broken, []

    def get(self, url, **_kwargs):
        self.asked.append(url)
        if self.broken:
            raise OSError("no answer")
        rows = next((rows for name, rows in self.lists.items() if name in url), None)
        return SimpleNamespace(json=lambda: [dict(row) for row in rows])


def written(day):
    return f"{day:%d-%b-%Y}"


def test_a_scan_finds_companies_with_a_date_coming_up():
    exchange = Exchange(
        meetings=[
            {"symbol": "A", "purpose": "Financial Results/Dividend", "date": written(TODAY + timedelta(days=2))},
            {"symbol": "A", "purpose": "Financial Results", "date": written(TODAY - timedelta(days=1))},
            {"symbol": "B", "purpose": "Fund Raising", "date": written(TODAY)},
        ],
        actions=[{"symbol": "B", "subject": "Interim Dividend - Rs 8 Per Share", "exDate": written(TODAY)},
                 {"symbol": "C", "subject": "Face Value Split", "exDate": "-"}],
    )
    history = Days({key: [90, 95, 98] for key in ("NSE:A", "NSE:B", "NSE:C")})
    market = reads(Kite(), http=exchange)
    soon = {"any": [rule({"field": "event.days_to_results"}, "lte", 5), rule({"field": "event.days_to_dividend"}, "lte", 5)]}
    outcome, members = run(document(soon), history, market, at(8))
    assert [members[f"NSE:{name}"].matched for name in "ABC"] == [True, True, False]
    assert outcome["status"] == "complete"
    shown = {check["name"]: check.get("shown") for check in members["NSE:A"].values["checks"]}
    assert shown == {"Days to the results": "2 days", "Days to the dividend date": "none announced"}
    asked = len(exchange.asked)
    run(document(soon), history, market, at(8, 30))
    assert len(exchange.asked) == asked  # kept for a few hours


def test_company_dates_that_cannot_be_read_are_unknown_not_absent():
    history = Days({"NSE:A": [90, 95, 98]})
    none_soon = {"all": [rule({"field": "event.days_to_results"}, "gt", 5)]}
    for exchange in (Exchange(broken=True), Exchange()):
        outcome, members = run(document(none_soon), history, reads(Kite(), http=exchange), at(8))
        assert members["NSE:A"].exclusion_reason == "company_dates_unknown" and outcome["status"] == "partial"


def test_company_dates_have_no_past_and_no_alert_of_their_own():
    soon = {"all": [rule({"field": "event.days_to_results"}, "lte", 5)]}
    with pytest.raises(ValueError, match="company dates"):
        ScreenerPipeline(candle_history=Days({"NSE:A": [1]})).past_results(document(soon), ["NSE:A"], as_of=at(18), sessions=20)
    with refused("checked by a scan"):
        compile_document(parse_workflow_dict({
            "version": 1, "name": "x", "session": "nse_equity", "instruments": ["NSE:A"],
            "stages": [{"id": "s", "type": "signal", "clock": "candle_close", "timeframe": "day", "conditions": soon}],
            "alerts": [{"id": "a", "source": "s"}],
        }))
    with refused("daily"):
        document({"all": [rule(CLOSE, "gt", 1)]}, soon)
