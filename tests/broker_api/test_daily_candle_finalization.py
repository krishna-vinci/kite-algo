import asyncio
import unittest
from datetime import date, datetime, timedelta

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs(stub_kite_orders=False)

from backend.broker_api.market.daily_candle_finalization import (
    IST,
    _load_kite_client,
    decide_finalization_window,
    finalize_daily_candles,
)


def _session(day: str, session_type: str = "REGULAR", close: str | None = "15:30:00"):
    return {
        "session_date": day,
        "session_type": session_type,
        "opens_at": None if session_type == "HOLIDAY" else "09:15:00",
        "closes_at": None if session_type == "HOLIDAY" else close,
        "verified": True,
    }


class FinalizationWindowTests(unittest.TestCase):
    def test_regular_session_runs_only_after_close_plus_delay(self):
        sessions = [_session("2026-09-04")]
        before = decide_finalization_window(
            sessions,
            now=datetime(2026, 9, 4, 15, 40, tzinfo=IST),
            require_current_session=True,
        )
        after = decide_finalization_window(
            sessions,
            now=datetime(2026, 9, 4, 15, 45, tzinfo=IST),
            require_current_session=True,
        )
        self.assertEqual(before.action, "wait")
        self.assertEqual(after.action, "run")

    def test_holiday_scheduler_skips(self):
        result = decide_finalization_window(
            [_session("2026-09-05", "HOLIDAY")],
            now=datetime(2026, 9, 5, 16, 0, tzinfo=IST),
            require_current_session=True,
        )
        self.assertEqual(result.action, "skip")
        self.assertEqual(result.reason, "NO_TRADING_SESSION_TODAY")

    def test_special_session_honors_its_actual_close(self):
        sessions = [_session("2026-11-08", "SPECIAL", "18:00:00")]
        result = decide_finalization_window(
            sessions,
            now=datetime(2026, 11, 8, 16, 0, tzinfo=IST),
            require_current_session=True,
        )
        self.assertEqual(result.action, "wait")
        self.assertEqual(result.final_at, datetime(2026, 11, 8, 18, 15, tzinfo=IST))

    def test_manual_recovery_uses_latest_final_session_on_weekend(self):
        result = decide_finalization_window(
            [
                _session("2026-09-04"),
                _session("2026-09-05", "HOLIDAY"),
            ],
            now=datetime(2026, 9, 5, 12, 0, tzinfo=IST),
            require_current_session=False,
        )
        self.assertEqual(result.action, "run")
        self.assertEqual(result.session_date, date(2026, 9, 4))


class _FakeIngestion:
    def __init__(self, outcomes):
        self.outcomes = {token: list(values) for token, values in outcomes.items()}
        self.calls = []

    async def ingest_historical_data(self, token, interval, **kwargs):
        self.calls.append((token, interval, kwargs))
        return self.outcomes[token].pop(0)


class DailyCandleFinalizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_empty_symbol_does_not_block_other_members_history(self):
        from unittest.mock import patch
        from backend.broker_api.market import daily_candle_finalization as finalizer
        from backend.broker_api.market import index_history

        with (
            patch.dict(finalizer.os.environ, {"CANDLE_FINALIZATION_SOURCE_LISTS": "Nifty500"}),
            patch.object(finalizer, "_load_calendar", return_value=[_session("2026-12-21")]),
            patch.object(finalizer, "load_finalization_instruments", return_value=[]) as load,
            patch.object(finalizer, "_load_kite_client"),
            patch.object(finalizer, "finalize_daily_candles", return_value={
                "status": "partial_success", "success_count": 499, "failures": [{"status": "no_data"}],
            }),
            patch.object(index_history, "repair_member_history", return_value={"pending": [], "unavailable_rosters": []}) as warm,
        ):
            result = await finalizer.run_daily_candle_finalization(
                require_current_session=True,
                now=datetime(2026, 12, 21, 16, tzinfo=IST),
            )
            warm.assert_awaited_once()
            self.assertEqual(warm.await_args.kwargs["source_lists"], ["Nifty500"])
            del finalizer.os.environ["CANDLE_FINALIZATION_SOURCE_LISTS"]
            await finalizer.run_daily_candle_finalization(
                require_current_session=True, now=datetime(2026, 12, 21, 16, tzinfo=IST),
            )
            load.assert_called_with(["Nifty500"])
            self.assertEqual(set(warm.await_args.kwargs["source_lists"]), {"Nifty50", "NiftyBank", "Nifty500"})
        self.assertIn("history", result)
        self.assertEqual(result["status"], "partial_success")

    async def test_force_refreshes_tail_sessions_and_rate_limits_globally(self):
        ingestion = _FakeIngestion({
            101: [{"status": "success", "last_session_date": "2026-09-04", "fetched": 3, "inserted": 1, "updated": 2}],
            202: [{"status": "success", "last_session_date": "2026-09-04", "fetched": 3, "inserted": 1, "updated": 2}],
        })
        sleeps = []

        result = await finalize_daily_candles(
            [
                {"instrument_token": 101, "tradingsymbol": "AAA"},
                {"instrument_token": 202, "tradingsymbol": "BBB"},
            ],
            session_date=date(2026, 9, 4),
            tail_sessions=[date(2026, 9, 2), date(2026, 9, 3), date(2026, 9, 4)],
            ingestion=ingestion,
            sleep_fn=lambda delay: _record_sleep(sleeps, delay),
        )

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["success_count"], 2)
        self.assertEqual(sleeps, [0.36])
        first_kwargs = ingestion.calls[0][2]
        self.assertTrue(first_kwargs["force_refresh"])
        self.assertEqual(first_kwargs["from_date"].astimezone(IST).date(), date(2026, 9, 2))
        self.assertEqual(first_kwargs["to_date"].astimezone(IST),
                         datetime(2026, 9, 4, 23, 59, 59, tzinfo=IST))

    async def test_preopen_rechecks_friday_on_monday_and_keeps_afternoon_pass(self):
        from unittest.mock import patch
        from backend.broker_api.market import daily_candle_finalization as finalizer

        now = datetime(2026, 9, 6, 17, tzinfo=IST)
        calls = []

        async def sleep(seconds):
            nonlocal now
            now += timedelta(seconds=seconds)
            if now.date() > date(2026, 9, 7):
                raise asyncio.CancelledError()

        async def run(**kwargs):
            window = decide_finalization_window(
                sessions, now=kwargs["now"], require_current_session=kwargs["require_current_session"]
            )
            calls.append((now.strftime("%a %H:%M"), window.session_date, kwargs.get("tail_session_count")))
            return {"status": "success"}

        sessions = [_session("2026-09-04"), _session("2026-09-07")]
        with patch.object(finalizer, "_load_calendar", return_value=sessions):
            with self.assertRaises(asyncio.CancelledError):
                await finalizer.schedule_daily_candle_finalization(
                    now_fn=lambda: now, sleep_fn=sleep, run_fn=run,
                )
        self.assertEqual(calls, [
            ("Sun 17:00", None, None),
            ("Mon 08:45", date(2026, 9, 4), 3),
            ("Mon 16:00", date(2026, 9, 7), None),
        ])

    async def test_preopen_overwrites_only_recent_verified_sessions_in_one_request(self):
        from unittest.mock import AsyncMock, patch
        from backend.broker_api.market import daily_candle_finalization as finalizer
        from backend.broker_api.market import index_history

        ingestion = _FakeIngestion({101: [{"status": "success", "last_session_date": "2026-09-04", "fetched": 3, "updated": 3}]})
        sessions = [
            _session("2026-08-31"),
            _session("2026-09-01"),
            _session("2026-09-02"),
            _session("2026-09-03", "HOLIDAY"),
            _session("2026-09-04"),
            dict(_session("2026-09-05"), verified=False),
            _session("2026-09-07"),
        ]
        with (
            patch.object(finalizer, "_load_calendar", return_value=sessions),
            patch.object(finalizer, "load_finalization_instruments",
                         return_value=[{"instrument_token": 101, "tradingsymbol": "AAA"}]),
            patch.object(finalizer, "_load_kite_client"),
            patch.object(finalizer, "CandleIngestion", return_value=ingestion),
            patch.object(index_history, "repair_member_history", new_callable=AsyncMock) as warm,
        ):
            await finalizer._refresh_previous_close(
                datetime(2026, 9, 7, 8, 45, tzinfo=IST), finalizer.run_daily_candle_finalization,
            )

        self.assertEqual(len(ingestion.calls), 1)
        token, interval, kwargs = ingestion.calls[0]
        self.assertEqual((token, interval), (101, "day"))
        self.assertTrue(kwargs["force_refresh"])
        # Three verified sessions back, and never the session about to open.
        self.assertEqual(kwargs["from_date"].astimezone(IST), datetime(2026, 9, 1, tzinfo=IST))
        self.assertEqual(kwargs["to_date"].astimezone(IST),
                         datetime(2026, 9, 4, 23, 59, 59, tzinfo=IST))
        warm.assert_not_awaited()

    async def test_preopen_skips_unverified_holiday_and_too_late_starts(self):
        from unittest.mock import AsyncMock, patch
        from backend.broker_api.market import daily_candle_finalization as finalizer

        run = AsyncMock()
        today = _session("2026-09-07")
        for session, hour, minute in (
            (dict(today, verified=False), 8, 45),
            (_session("2026-09-07", "HOLIDAY"), 8, 45),
            (dict(today, opens_at="08:50:00"), 8, 45),
            (today, 9, 1),
        ):
            with patch.object(finalizer, "_load_calendar", return_value=[session]):
                await finalizer._refresh_previous_close(datetime(2026, 9, 7, hour, minute, tzinfo=IST), run)
        with (
            patch.object(finalizer, "_load_calendar", return_value=[today]),
            patch.object(finalizer, "monotonic", side_effect=[0, 660]),
        ):
            await finalizer._refresh_previous_close(datetime(2026, 9, 7, 8, 45, tzinfo=IST), run)
        run.assert_not_awaited()

    async def test_preopen_timeout_is_reported_without_an_empty_error(self):
        from unittest.mock import AsyncMock, patch
        from backend.broker_api.market import daily_candle_finalization as finalizer

        run = AsyncMock(side_effect=asyncio.TimeoutError())
        with patch.object(finalizer, "_load_calendar", return_value=[_session("2026-09-07")]):
            with self.assertRaisesRegex(RuntimeError, "Previous close refresh timed out"):
                await finalizer._refresh_previous_close(datetime(2026, 9, 7, 8, 45, tzinfo=IST), run)
        run.assert_awaited_once()

    async def test_earlier_candles_cannot_confirm_a_missing_target_close(self):
        from unittest.mock import AsyncMock, patch

        from backend.broker_api.market.candle_ingestion import CandleIngestion, CandleStorage

        ingestion = CandleIngestion(None)
        earlier = dict(date=datetime(2026, 9, 3, tzinfo=IST), open=100, high=100, low=100, close=100)
        target = dict(earlier, date=datetime(2026, 9, 4, tzinfo=IST))
        fetch = AsyncMock(side_effect=[[earlier], [target, earlier]])
        with patch.object(ingestion, "_fetch_historical_chunked", fetch), patch.object(
            CandleStorage, "upsert_candles", return_value=(0, 1)
        ):
            result = await finalize_daily_candles(
                [{"instrument_token": 101}, {"instrument_token": 102}],
                session_date=date(2026, 9, 4),
                tail_sessions=[date(2026, 9, 3), date(2026, 9, 4)],
                ingestion=ingestion, retry_delays=(), sleep_fn=AsyncMock(),
            )
        self.assertEqual(result["status"], "partial_success")
        self.assertEqual(result["failures"][0]["error"], "Missing daily close for 2026-09-04 IST")

    async def test_retries_are_bounded_and_failure_is_reported(self):
        ingestion = _FakeIngestion({
            101: [
                {"status": "error", "error": "timeout-1"},
                {"status": "no_data", "message": "timeout-2"},
                {"status": "error", "error": "timeout-3"},
            ],
        })
        sleeps = []

        result = await finalize_daily_candles(
            [{"instrument_token": 101, "tradingsymbol": "AAA"}],
            session_date=date(2026, 9, 4),
            tail_sessions=[date(2026, 9, 4)],
            ingestion=ingestion,
            retry_delays=(2.0, 10.0),
            sleep_fn=lambda delay: _record_sleep(sleeps, delay),
        )

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["failure_count"], 1)
        self.assertEqual(result["failures"][0]["attempts"], 3)
        self.assertEqual(sleeps, [2.0, 10.0])


class _FakeSession:
    def close(self):
        return None


class _FakeKite:
    def __init__(self):
        self.profile_calls = 0

    def profile(self):
        self.profile_calls += 1
        raise RuntimeError("invalid token")


class AuthenticationValidationTests(unittest.TestCase):
    def test_invalid_system_token_fails_before_universe_ingestion(self):
        from unittest.mock import patch

        kite = _FakeKite()
        with (
            patch("backend.broker_api.market.daily_candle_finalization.SessionLocal", return_value=_FakeSession()),
            patch("backend.broker_api.market.daily_candle_finalization.get_system_access_token", return_value="expired"),
            patch("backend.broker_api.market.daily_candle_finalization.build_kite_client", return_value=kite),
        ):
            with self.assertRaisesRegex(RuntimeError, "invalid token"):
                _load_kite_client()
        self.assertEqual(kite.profile_calls, 1)


async def _record_sleep(target, delay):
    target.append(delay)
    await asyncio.sleep(0)


if __name__ == "__main__":
    unittest.main()
