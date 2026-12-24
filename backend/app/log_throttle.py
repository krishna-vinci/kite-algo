from __future__ import annotations

import logging
import time
from typing import Callable, Optional


class ThrottledFailureLog:
    """Rate-limit failure warnings while counting suppressed occurrences."""

    def __init__(
        self,
        subject: str,
        *,
        interval: float = 30.0,
        clock: Optional[Callable[[], float]] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self._subject = subject
        self._interval = interval
        self._clock = clock or time.monotonic
        self._logger = logger or logging.getLogger(__name__)
        self._last_logged: Optional[float] = None
        self._suppressed = 0
        self._failures = 0
        self._first_failure: Optional[float] = None

    def failure(self, exc: BaseException) -> None:
        now = self._clock()
        self._failures += 1
        if self._first_failure is None:
            self._first_failure = now
        summary = str(exc).replace("\r", " ").replace("\n", " ")[:160]
        detail = f"{type(exc).__name__}: {summary}"
        self._logger.debug("%s failed: %s", self._subject, detail, exc_info=exc)
        if self._last_logged is not None and now - self._last_logged < self._interval:
            self._suppressed += 1
            return
        suffix = f" ({self._suppressed} more since last log)" if self._suppressed else ""
        self._logger.warning("%s failed: %s%s", self._subject, detail, suffix)
        self._last_logged = now
        self._suppressed = 0

    def success(self) -> None:
        if not self._failures:
            return
        now = self._clock()
        elapsed = now - self._first_failure if self._first_failure is not None else 0.0
        self._logger.info(
            "%s recovered after %d failures (%.1fs)", self._subject, self._failures, max(0.0, elapsed)
        )
        self._failures = 0
        self._first_failure = None
        self._last_logged = None
        self._suppressed = 0
