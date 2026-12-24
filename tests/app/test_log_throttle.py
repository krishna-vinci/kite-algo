import logging

from backend.app.log_throttle import ThrottledFailureLog


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def test_failure_warning_is_throttled_and_reports_suppressed_count(caplog):
    clock = FakeClock()
    throttle = ThrottledFailureLog("REST order book poll", clock=clock)

    with caplog.at_level(logging.WARNING, logger="backend.app.log_throttle"):
        for i in range(10):
            throttle.failure(RuntimeError(f"boom {i}"))
            clock.advance(2.0)
        clock.now = 31.0
        throttle.failure(RuntimeError("late failure"))

    assert _warnings(caplog) == [
        "REST order book poll failed: RuntimeError: boom 0",
        "REST order book poll failed: RuntimeError: late failure (9 more since last log)",
    ]


def test_success_logs_recovery_and_next_failure_logs_immediately(caplog):
    clock = FakeClock()
    throttle = ThrottledFailureLog("REST order book poll", clock=clock)

    with caplog.at_level(logging.INFO, logger="backend.app.log_throttle"):
        throttle.failure(RuntimeError("down"))
        clock.advance(2.0)
        throttle.failure(RuntimeError("still down"))
        clock.advance(3.0)
        throttle.success()
        throttle.success()
        throttle.failure(RuntimeError("down again"))

    infos = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert infos == ["REST order book poll recovered after 2 failures (5.0s)"]
    assert _warnings(caplog) == [
        "REST order book poll failed: RuntimeError: down",
        "REST order book poll failed: RuntimeError: down again",
    ]


def test_traceback_only_at_debug_and_summary_truncated_to_160_chars(caplog):
    clock = FakeClock()
    throttle = ThrottledFailureLog("REST order book poll", clock=clock)

    with caplog.at_level(logging.WARNING, logger="backend.app.log_throttle"):
        try:
            raise ValueError("x" * 200 + "\nsecond line")
        except ValueError as exc:
            throttle.failure(exc)

    warning_records = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warning_records) == 1
    assert warning_records[0].exc_info is None
    assert warning_records[0].getMessage() == (
        "REST order book poll failed: ValueError: " + "x" * 160
    )
    assert "Traceback" not in caplog.text

    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="backend.app.log_throttle"):
        try:
            raise ValueError("boom")
        except ValueError as exc:
            throttle.failure(exc)

    debug_records = [r for r in caplog.records if r.levelno == logging.DEBUG]
    assert len(debug_records) == 1
    assert debug_records[0].exc_info is not None
    assert "Traceback (most recent call last):" in caplog.text
