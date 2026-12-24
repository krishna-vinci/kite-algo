from contextlib import nullcontext
from datetime import date, datetime, time, timezone
from types import SimpleNamespace

import pytest

from backend.assistant import notebook_changes as nc

NOW = datetime(2024, 12, 23, 12, 0, tzinfo=timezone.utc)
MONDAY = date(2024, 12, 23)


def report(as_of="2024-12-20", up=30, top="S00", bottom="S01", lows=None):
    members = [
        dict(symbol=f"S{n:02d}", advancing=n < up, above_low_40d_pct=float(n))
        for n in range(50)
    ]
    for symbol, value in (lows or {}).items():
        members[int(symbol[1:])]["above_low_40d_pct"] = value
    info = dict(
        status="complete",
        covered_sessions=30,
        leaders=[dict(symbol=top, points=9.0)] if top else [],
        laggards=[dict(symbol=bottom, points=-9.0)] if bottom else [],
    )
    return dict(as_of=as_of, members=members, attribution={"30": info})


def day(number, trading=True, verified=True):
    return SimpleNamespace(
        session_date=date(2024, 12, number),
        verified=verified,
        opens_at=time(9, 15) if trading else None,
        closes_at=time(15, 30) if trading else None,
    )


def factory(rows, stored, asked=None):
    def scalar(query, params):
        if asked is not None:
            asked.append(params)
        return stored

    db = SimpleNamespace(
        execute=lambda query, params: SimpleNamespace(all=lambda: rows), scalar=scalar
    )
    return lambda: nullcontext(db)


def test_previous_skips_closed_days_only():
    asked = []
    rows = [day(22, trading=False), day(21, trading=False), day(20), day(19)]
    found = nc.previous(factory(rows, report(), asked), MONDAY, NOW)
    assert found["as_of"] == "2024-12-20"
    assert asked == [dict(session=date(2024, 12, 20), version=nc.briefs.VERSION)]


@pytest.mark.parametrize(
    "rows,stored,reason",
    [
        ([], report(), "could not be verified"),
        ([day(20)], report(), "could not be verified"),  # Weekend rows are missing.
        ([day(22, verified=False)], report(), "could not be verified"),
        ([day(22)], None, "No close report was recorded for 2024-12-22"),
        ([day(22)], report(), "No close report was recorded for 2024-12-22"),
    ],
)
def test_previous_never_falls_back(rows, stored, reason):
    with pytest.raises(ValueError, match=reason):
        nc.previous(factory(rows, stored), MONDAY, NOW)


@pytest.mark.parametrize(
    "name,after,changed,detail",
    [
        ("breadth", dict(up=34), False, "Advancing stocks 30 to 34"),
        ("breadth", dict(up=35), True, "Advancing stocks 30 to 35"),
        ("breadth", dict(up=25), True, "Advancing stocks 30 to 25"),
        ("leaders", dict(), False, "Added most S00, removed most S01"),
        ("leaders", dict(top="S02"), True, "Added most S00 to S02, removed most S01"),
        (
            "leaders",
            dict(bottom=None),
            True,
            "Added most S00, removed most S01 to None",
        ),
        ("low40", dict(lows={"S00": 8.5}), False, "Same 10 stocks"),
        ("low40", dict(lows={"S20": 0.5}), True, "Entered S20. Left S09"),
    ],
)
def test_compare_thresholds(name, after, changed, detail):
    assert nc.compare(name, report(), report("2024-12-23", **after)) == (
        changed,
        detail,
    )


@pytest.mark.parametrize("side", [0, 1])
def test_compare_reports_missing_data(side):
    reports = [report(), report("2024-12-23", up=40, top="S05", lows={"S20": 0.5})]
    broken = reports[side]
    broken["members"][3].update(advancing=None, above_low_40d_pct=None)
    broken["attribution"]["30"].update(status="partial", covered_sessions=12)
    for name, reason in (
        ("breadth", "49 of 50"),
        ("low40", "49 of 50"),
        ("leaders", "12 of 30"),
    ):
        changed, detail = nc.compare(name, *reports)
        assert changed is None and reason in detail and broken["as_of"] in detail
    del broken["members"], broken["attribution"]
    assert all(nc.compare(name, *reports)[0] is None for name in nc.SECTIONS)


def test_roster_change():
    after = report("2024-12-23", up=40, lows={"S20": 0.5})
    after["members"][20]["symbol"] = "NEW"
    changed, detail = nc.compare("breadth", report(), after)
    assert changed is None and "membership changed" in detail
    changed, detail = nc.compare("low40", report(), after)
    assert changed and "Entered NEW" in detail and "membership also changed" in detail
