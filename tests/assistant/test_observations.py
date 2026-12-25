from datetime import datetime, timedelta

from backend.assistant.observations import sample
from backend.market.market_hours import IST

NOW = datetime(2026, 12, 21, 10, 10, tzinfo=IST)


def chain():
    def row(strike):
        return {
            "strike": strike,
            "CE": {
                "token": strike,
                "tsym": f"NIFTY26D22{strike}CE",
                "updated_at": NOW.isoformat(),
                "oi": 200,
                "ltp": 7.25,
                "vega": 4.2,
            },
        }

    return dict(
        underlying="NIFTY",
        updated_at=NOW.isoformat(),
        spot_ltp=25001,
        health={"spot_live": True, "spot_age_sec": 2},
        per_expiry={
            "2026-12-22": dict(
                atm_strike=25000, rows=[row(k) for k in range(24700, 25350, 50)]
            ),
            "2026-12-29": dict(atm_strike=25000, rows=[]),
        },
    )


def test_nearest_eleven_strikes_plus_tracked_legs_with_exact_oi_baseline():
    result = sample(
        NOW, chain(), {24700}, set(), {"2026-12-22:NIFTY26D2225000CE:25000": 180}
    )
    assert [leg["strike"] for leg in result["legs"]] == list(range(24700, 25300, 50))
    assert result["missing_quotes"] == 11  # no puts
    atm = next(leg for leg in result["legs"] if leg["strike"] == 25000)
    assert atm["oi_first_seen"] == 180
    assert atm["oi"] == 200
    assert atm["vega"] == 4.2 and atm["theta"] is None  # missing stays missing
    assert result["legs"][0]["oi_first_seen"] == 200


def test_unknown_spot_stale_and_future_quotes_never_become_evidence():
    snap = chain()
    for row, age in zip(snap["per_expiry"]["2026-12-22"]["rows"][1:3], (120, -1)):
        row["CE"]["updated_at"] = (NOW - timedelta(seconds=age)).isoformat()
    result = sample(NOW, snap, set(), set(), {})
    assert result["missing_quotes"] == 13
    assert all(leg["strike"] >= 24850 for leg in result["legs"])
    snap["health"]["spot_live"] = False
    assert sample(NOW, snap, set(), set(), {})["status"] == "gap"


def test_bad_oi_is_missing_and_zero_is_a_valid_first_observation():
    snap = chain()
    for row, oi in zip(snap["per_expiry"]["2026-12-22"]["rows"][1:], (0, -1, True, 10.5, "12", 240)):
        row["CE"]["oi"] = oi
    result = sample(NOW, snap, set(), set(), {})
    assert [leg["oi_first_seen"] for leg in result["legs"][:6]] == [0, None, None, None, None, 240]
